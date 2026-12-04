"""Scorecard development: split, bin, select, fit, scale and evaluate.

Binning rules are refitted on the training rows only, with each indicator's
saved spec, so test and out-of-time (OOT) metrics are honest. Variables are
selected in logged steps: the information value floor and the strongest
candidates by IV, variance inflation, then a backward elimination on
coefficient sign and significance that also enforces the largest number of
variables in the model. That elimination follows the rules of
``kivi.selection.stepwise(direction="backward")``, and every fit, VIF and
p-value comes from :mod:`kivi.selection`. Forced variables skip every step and
always stay. WOE, IV and PSI come from kivi through
:mod:`kivi_ui.analytics.binning`.
"""

import warnings
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
from kivi import selection
from pydantic import BaseModel, Field, model_validator

from . import binning, grades, metrics
from .binning import BinningError, BinSpec

# VIFs within this relative difference of the largest tie, as in kivi.selection.vif_filter.
_TIE = 1e-10
# Selection steps whose value is the p-value of the variable that goes.
P_VALUE_RULES = ("pvalue", "max_variables", "forced_sign")


class TrainConfig(BaseModel):
    oot_months: int = Field(3, ge=0, le=24, description="Last N months held out as out-of-time")
    test_ratio: float = Field(0.3, ge=0, le=0.5, description="Random share of in-time rows held out")
    seed: int = 42
    iv_min: float = Field(0.02, ge=0, le=1)
    vif_max: float = Field(5.0, ge=1, le=100)
    p_max: float = Field(0.05, gt=0, le=1)
    require_positive: bool = Field(True, description="Drop variables whose WOE coefficient is not positive")
    max_features: int = Field(
        12, ge=1, le=40, description="Candidates that enter selection: forced ones, then the strongest by IV"
    )
    max_variables: int | None = Field(
        None, ge=1, le=40, description="Most variables in the model, forced ones included; None for no limit"
    )
    forced: list[str] = Field(
        default_factory=list, max_length=40, description="Indicator ids kept whatever the selection rules say"
    )
    base_score: int = Field(600, ge=100, le=1000)
    base_odds: float = Field(20, gt=0, le=1000)
    pdo: float = Field(50, gt=0, le=200)

    @model_validator(mode="after")
    def _forced_fit_the_limits(self) -> "TrainConfig":
        if len(set(self.forced)) != len(self.forced):
            raise ValueError("forced must not repeat a variable")
        count = len(self.forced)
        if count > self.max_features:
            raise ValueError(f"max_features must be at least the {count} forced variables")
        if self.max_variables is not None and count > self.max_variables:
            raise ValueError(f"max_variables must be at least the {count} forced variables")
        return self


class TrainingError(ValueError):
    def __init__(self, code: str, message: str, **detail: Any):
        super().__init__(message)
        self.code, self.detail = code, detail


@dataclass
class Candidate:
    indicator_id: str
    code: str
    name: str
    name_en: str | None
    column: str
    kind: str
    unit: str | None
    spec: dict[str, Any]
    header: str | None = None  # the column's header as uploaded; scoring matches on it


@dataclass
class Fit:
    """A logistic regression from kivi.selection, indexed by variable code."""

    intercept: float
    coef: pd.Series
    se: pd.Series
    z: pd.Series
    p_value: pd.Series
    log_likelihood: float


def _f(value, digits: int = 6):
    return None if value is None or not np.isfinite(value) else round(float(value), digits)


def _p(value):
    return None if value is None or not np.isfinite(value) else float(f"{float(value):.4g}")


def split_rows(index: pd.Index, dates: pd.Series | None, config: TrainConfig) -> tuple[pd.Series, list[str]]:
    """Label each row train / test / oot."""
    notes: list[str] = []
    split = pd.Series("train", index=index)
    if dates is not None and config.oot_months:
        months = pd.to_datetime(dates, errors="coerce").dt.to_period("M")
        ordered = sorted(months.dropna().unique())
        if len(ordered) > config.oot_months:
            split[months.isin(ordered[-config.oot_months :])] = "oot"
        else:
            notes.append("too_few_months_for_oot")
    elif config.oot_months:
        notes.append("no_date_for_oot")
    if config.test_ratio:
        in_time = split.index[split == "train"]
        rng = np.random.default_rng(config.seed)
        chosen = rng.choice(len(in_time), size=int(round(len(in_time) * config.test_ratio)), replace=False)
        split[in_time[chosen]] = "test"
    return split, notes


def _vif(frame: pd.DataFrame) -> pd.Series:
    """kivi's VIF of each column; 1 for a single column."""
    if frame.shape[1] < 2:
        return pd.Series(1.0, index=frame.columns)
    return selection.vif(frame).rename_axis(None).rename(None)


def _logit(x: pd.DataFrame, y: pd.Series) -> Fit:
    codes = list(x.columns)
    # kivi reserves the label "intercept"; an indicator code can be "intercept", a label cannot have spaces.
    labels = ["intercept (variable)" if code == "intercept" else code for code in codes]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # convergence is checked below
        try:
            table = selection.logistic_regression(x.set_axis(labels, axis=1), y)
        except ValueError as error:  # kivi.selection.SeparationError is a ValueError
            raise TrainingError(
                "fit_failed", f"The logistic regression could not be fitted: {error}"
            ) from error
    if not table.attrs["converged"]:
        raise TrainingError("fit_failed", "The logistic regression did not converge")
    rows = table.iloc[1:].set_axis(codes)
    return Fit(
        intercept=float(table["coef"].iloc[0]),
        coef=rows["coef"],
        se=rows["se"],
        z=rows["z"],
        p_value=rows["p_value"],
        log_likelihood=float(table.attrs["log_likelihood"]),
    )


def eliminate(
    x: pd.DataFrame, y: pd.Series, forced: list[str], config: TrainConfig
) -> tuple[Fit, list[tuple[str, str, float]]]:
    """Backward elimination by the rules of ``kivi.selection.stepwise(direction="backward")``.

    Returns the fit of the variables that stay and each removal, in order, as
    (code, rule, value). The model is refitted after each removal. A variable
    fails with a p-value above `p_max` (rule ``pvalue``) or, with
    `require_positive`, a coefficient that is not positive (``sign``); the
    failing one with the smallest z goes first, signed with `require_positive`
    so that wrong signs go before weak variables. Forced variables never go:
    with `require_positive` their coefficients must be positive on their own,
    and when another variable turns one negative, the free variable with the
    smallest z goes (``forced_sign``). Once nothing fails, the largest p-values
    go until no more than `max_variables` are left (``max_variables``).
    """
    keep = list(x.columns)
    positive = config.require_positive
    if forced and positive:
        alone = _logit(x[[code for code in keep if code in forced]], y)
        negative = [code for code, value in alone.coef.items() if value <= 0]
        if negative:
            raise TrainingError(
                "forced_not_positive",
                "The forced variables need positive coefficients on their own, but "
                f"{', '.join(negative)} gets a coefficient of at most 0",
                codes=negative,
            )
    removed: list[tuple[str, str, float]] = []
    while True:
        if not keep:
            raise TrainingError("no_features_left", "Every candidate was removed during selection")
        fit = _logit(x[keep], y)
        coef, z, p_value = fit.coef[keep], fit.z[keep], fit.p_value[keep]
        free = pd.Series([code not in forced for code in keep], index=keep)
        failing = p_value > config.p_max
        if positive:
            failing |= coef <= 0
        failing &= free
        rule = None
        if positive and not failing.any() and (coef[~free] <= 0).any():
            failing, rule = free, "forced_sign"
        if config.max_variables is not None and len(keep) > config.max_variables and not failing.any():
            failing, rule = free, "max_variables"
        if not failing.any():
            return fit, removed
        worst = (z if positive else z.abs())[failing].idxmin()
        if rule is None:
            rule = "sign" if positive and coef[worst] <= 0 else "pvalue"
        removed.append((worst, rule, float(coef[worst] if rule == "sign" else p_value[worst])))
        keep.remove(worst)


def _unusable(c: Candidate, detail: str) -> TrainingError:
    return TrainingError(
        "forced_unusable", f"The forced variable {c.code} cannot enter the model: {detail}", variable=c.code
    )


def train(
    frame: pd.DataFrame,
    y: pd.Series,
    dates: pd.Series | None,
    candidates: list[Candidate],
    config: TrainConfig,
    progress: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """Develop a scorecard on labelled rows. `frame` holds the candidates' columns.

    `progress`, when given, is called with the share of the work done at each
    step boundary: binning ends at 0.6, selection at 0.88, evaluation at 0.96.
    """
    step = progress or (lambda _share: None)
    forced_ids = set(config.forced)
    missing = forced_ids - {c.indicator_id for c in candidates}
    if missing:
        raise TrainingError(
            "forced_missing", "Every forced variable must be one of the candidates", ids=sorted(missing)
        )
    split, notes = split_rows(frame.index, dates, config)
    train_idx = split.index[split == "train"]
    y_train = y[train_idx]
    if y_train.sum() < 20 or (len(y_train) - y_train.sum()) < 20:
        raise TrainingError(
            "too_few_events",
            "The training sample needs at least 20 bad and 20 good rows",
            bad=int(y_train.sum()),
            rows=int(len(y_train)),
        )

    # 1. Bin each candidate on the training rows and encode every row with its WOE.
    encoded, fitted, screening, steps = {}, {}, [], []
    forced: list[str] = []
    for c in candidates:
        is_forced = c.indicator_id in forced_ids
        values = frame[c.column]
        spec = BinSpec(**c.spec)
        if c.kind == "category" and spec.method not in binning.CATEGORY_METHODS:
            spec = spec.model_copy(update={"method": "category"})
        entry = {"code": c.code, "name": c.name, "name_en": c.name_en, "forced": is_forced}
        try:
            rule, _ = binning.fit(values[train_idx], y_train, spec, c.kind)
            report = binning.report(rule, values[train_idx], y_train)
        except BinningError as error:
            if is_forced:
                raise _unusable(c, f"binning failed: {error}") from error
            screening.append(
                {**entry, "iv": None, "selected": False, "reason": "binning_failed", "detail": str(error)}
            )
            continue
        woe = {b["code"]: b["woe"] for b in report["bins"]}
        column = rule.assign(values).map(woe).fillna(0.0).astype(float)
        if column[train_idx].nunique() < 2:
            # One WOE on every training row: no information, and kivi's VIF and fit reject it.
            detail = "every training row falls in one bin"
            if is_forced:
                raise _unusable(c, detail)
            screening.append(
                {**entry, "iv": report["iv"], "selected": False, "reason": "binning_failed", "detail": detail}
            )
            continue
        encoded[c.code] = column
        fitted[c.code] = (c, rule, report, spec)
        screening.append({**entry, "iv": report["iv"], "selected": True, "reason": None})
        if is_forced:
            forced.append(c.code)

    by_code = {s["code"]: s for s in screening}
    iv = {code: fitted[code][2]["iv"] or 0 for code in fitted}

    def drop(code: str, reason: str, value: float | None = None) -> None:
        # P-values keep 4 significant digits: a variable over `max_variables` may have a tiny one.
        shown = _p(value) if reason in P_VALUE_RULES else _f(value)
        by_code[code].update(selected=False, reason=reason, value=shown)
        steps.append({"rule": reason, "feature": code, "value": shown})

    step(0.6)
    # 2. Information value floor, then the forced variables and the strongest others up to
    # `max_features`. Candidates stay in order of IV, which breaks the ties of the later steps.
    free = [code for code in fitted if code not in forced]
    strong = [code for code in free if iv[code] >= config.iv_min]
    for code in free:
        if code not in strong:
            drop(code, "iv", iv[code])
    strong.sort(key=lambda code: -iv[code])
    room = config.max_features - len(forced)
    for code in strong[room:]:
        drop(code, "max_features", iv[code])
    keep = sorted(forced + strong[:room], key=lambda code: -iv[code])
    if not keep:
        raise TrainingError("no_features_left", "No candidate passed the information value floor")

    x_all = pd.DataFrame(encoded)
    x_train = x_all.loc[train_idx]

    step(0.7)
    # 3. Variance inflation: drop the most collinear free variable until no free one is above the
    # limit; of tied VIFs, the lowest IV goes, as kivi.selection.vif_filter does with IV priority.
    while len(keep) > 1:
        vif = _vif(x_train[keep])
        free_vif = vif[[code for code in keep if code not in forced]]
        if free_vif.empty or free_vif.max() <= config.vif_max:
            break
        largest = free_vif.max()
        worst = free_vif.index[free_vif >= largest * (1 - _TIE)][-1]
        keep.remove(worst)
        drop(worst, "vif", largest)

    step(0.8)
    # 4. Coefficient sign and significance, down to `max_variables`.
    fit, removed = eliminate(x_train[keep], y_train, forced, config)
    for code, reason, value in removed:
        keep.remove(code)
        drop(code, reason, value)

    step(0.88)
    # 5. Scale and score every row.
    factor, offset = metrics.pdo_scale(config.base_score, config.base_odds, config.pdo)
    intercept = fit.intercept
    logit = intercept + x_all[keep].to_numpy() @ fit.coef[keep].to_numpy()
    probability = pd.Series(1 / (1 + np.exp(-logit)), index=frame.index)
    score = pd.Series(metrics.to_score(probability.to_numpy(), factor, offset), index=frame.index)

    step(0.92)
    # 6. Evaluate each split.
    present = [s for s in ("train", "test", "oot") if (split == s).any()]
    evaluation: dict[str, Any] = {}
    for name in present:
        idx = split.index[split == name]
        ys = y[idx]
        entry: dict[str, Any] = {"rows": int(len(idx)), "bad": int(ys.sum()), "bad_rate": _f(ys.mean())}
        if dates is not None:
            d = pd.to_datetime(dates[idx], errors="coerce").dropna()
            entry["period"] = [str(d.min().to_period("M")), str(d.max().to_period("M"))] if len(d) else None
        if ys.nunique() == 2:
            entry["roc"] = metrics.roc(ys, probability[idx].to_numpy())
        evaluation[name] = entry
    cuts = metrics.band_edges(score[train_idx])
    reference_bands = metrics.band_codes(score[train_idx], cuts)
    for name in present:
        idx = split.index[split == name]
        evaluation[name]["bands"] = metrics.bands(score[idx], y[idx], cuts)
        if name != "train":
            evaluation[name]["psi"] = _f(metrics.psi(reference_bands, metrics.band_codes(score[idx], cuts)))
    focus = "oot" if "oot" in present else "test" if "test" in present else "train"
    focus_idx = split.index[split == focus]

    step(0.96)
    # 7. Scorecard points and per-variable diagnostics.
    final_vif = _vif(x_train[keep])
    base_points = offset - factor * intercept
    features = []
    for code in keep:
        c, rule, report, spec = fitted[code]
        coefficient = float(fit.coef[code])
        bins = [
            {**b, "points": int(round(-factor * coefficient * (b["woe"] or 0) + base_points / len(keep)))}
            for b in report["bins"]
        ]
        groups = rule.assign(frame[c.column])
        stability = {
            name: _f(metrics.psi(groups[train_idx], groups[split.index[split == name]]))
            for name in present
            if name != "train"
        }
        features.append(
            {
                "indicator_id": c.indicator_id,
                "code": code,
                "name": c.name,
                "name_en": c.name_en,
                "column": c.column,
                "header": c.header,
                "kind": c.kind,
                "unit": c.unit,
                "forced": code in forced,
                "coefficient": _f(coefficient),
                "std_err": _f(float(fit.se[code])),
                "p_value": float(f"{float(fit.p_value[code]):.4g}"),
                "vif": _f(float(final_vif[code]), 4),
                "iv": report["iv"],
                "trend": report["trend"],
                "psi": stability,
                "spec": spec.model_dump(),
                "rule": rule.to_dict(),
                "bins": bins,
            }
        )
    features.sort(key=lambda f: -(f["iv"] or 0))
    # McFadden's pseudo R-squared compares the fit with the intercept-only model.
    rate = float(y_train.mean())
    null_log_likelihood = len(y_train) * (rate * np.log(rate) + (1 - rate) * np.log(1 - rate))

    return {
        "features": features,
        "intercept": _f(intercept),
        "scale": {
            "base_score": config.base_score,
            "base_odds": config.base_odds,
            "pdo": config.pdo,
            "factor": _f(factor),
            "offset": _f(offset),
        },
        "evaluation": evaluation,
        "focus": focus,
        "gains": metrics.gains(score[focus_idx], y[focus_idx]),
        "score_stats": {
            "min": int(score.min()),
            "max": int(score.max()),
            "mean": _f(score[train_idx].mean(), 1),
        },
        "band_cuts": cuts,
        "selection": {"candidates": screening, "steps": steps},
        "fit": {
            "pseudo_r2": _f(1 - fit.log_likelihood / null_log_likelihood),
            "log_likelihood": _f(fit.log_likelihood),
            "aic": _f(2 * (len(keep) + 1) - 2 * fit.log_likelihood),
            "rows": int(len(train_idx)),
        },
        "notes": notes,
    }


def score_frame(result: dict[str, Any], frame: pd.DataFrame) -> pd.DataFrame:
    """Apply a trained version to new rows: probability and score."""
    logit = np.full(len(frame), float(result["intercept"]))
    for feature in result["features"]:
        rule = binning.Rule.from_dict(feature["rule"])
        woe = {b["code"]: b["woe"] for b in feature["bins"]}
        encoded = rule.assign(frame[feature["column"]]).map(woe).fillna(0.0).astype(float).to_numpy()
        logit += float(feature["coefficient"]) * encoded
    probability = 1 / (1 + np.exp(-logit))
    scale = result["scale"]
    score = metrics.to_score(probability, float(scale["factor"]), float(scale["offset"]))
    # The probability is returned to six decimals; grade that value, so the two always agree.
    rounded = np.round(probability, 6)
    return pd.DataFrame(
        {"score": score.astype(int), "probability": rounded, "grade": grades.grades(rounded).to_numpy()},
        index=frame.index,
    )
