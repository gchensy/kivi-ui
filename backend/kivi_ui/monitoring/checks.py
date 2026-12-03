"""The checks a monitor can run. Each returns a headline value and the detail behind it.

Dataset checks (``indicator_psi``, ``indicator_iv``, ``score_psi``, ``model_ks``) split a dated
sample by month and compare every month with a reference period: by default the model's training
months when the sample is its training dataset, otherwise the first half of the months. The
headline is the latest month, or for ``indicator_iv`` the last few labelled months together.
Strategy checks (``approval_rate``, ``rule_hit_rate``) compare the last days of
decision logs with the days before them.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pandas as pd
from kivi.monitoring import information_table
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..analytics import binning, grades, metrics
from ..analytics.training import score_frame
from ..data import store
from ..models import Dataset, DecisionLog, Indicator, ModelVersion, Monitor, StrategyVersion
from ..rules.dsl import Definition
from .schedule import zone

KINDS = (
    "indicator_psi",
    "indicator_iv",
    "score_psi",
    "model_ks",
    "calibration",
    "approval_rate",
    "rule_hit_rate",
)
TARGET = {
    "indicator_psi": "model_or_indicators",
    "indicator_iv": "model_or_indicators",
    "score_psi": "model",
    "model_ks": "model",
    "calibration": "model",
    "approval_rate": "strategy",
    "rule_hit_rate": "strategy",
}
DEFAULT_THRESHOLDS = {
    "indicator_psi": {"warn": 0.10, "alert": 0.25},
    # Relative IV drop of the last labelled months against same-size windows of the reference
    # period. On the demo's ~300 bads per 3-month window, weak variables (IV 0.1-0.15) already move
    # by about a third between reference windows, hence the wide band.
    "indicator_iv": {"warn": 0.40, "alert": 0.60},
    "score_psi": {"warn": 0.10, "alert": 0.25},
    "model_ks": {"warn": 0.10, "alert": 0.20},  # relative KS drop against the reference period
    # Actual bads over the bads the model expected, minus 1, either way: 0.2 is 20% off.
    "calibration": {"warn": 0.20, "alert": 0.40},
    "approval_rate": {"warn": 0.05, "alert": 0.10},  # absolute change, either direction
    "rule_hit_rate": {"warn": 0.05, "alert": 0.10},
}
SHIFT_KINDS = {"approval_rate", "rule_hit_rate"}
# Kinds whose value can be off either way: the level compares its size.
TWO_SIDED = SHIFT_KINDS | {"calibration"}


class CheckError(Exception):
    """A check that cannot run with its current configuration or data."""

    def __init__(self, code: str, message: str, **detail: Any):
        super().__init__(message)
        self.code, self.detail = code, detail


@dataclass
class Outcome:
    value: float | None
    detail: dict[str, Any] = field(default_factory=dict)


def level_of(kind: str, value: float | None, thresholds: dict[str, float]) -> str:
    if value is None:
        return "normal"
    v = abs(value) if kind in TWO_SIDED else value
    return "alert" if v >= thresholds["alert"] else "warn" if v >= thresholds["warn"] else "normal"


def _r(value: float | None, digits: int = 6) -> float | None:
    if value is None or pd.isna(value):
        return None
    return round(float(value), digits)


# ---- Dated samples -------------------------------------------------------------------------


def resolve(dataset: Dataset, *names: str | None) -> str | None:
    """The SQL column of `dataset` matching the first name given (column name, header or code).

    Give the uploaded header first: SQL names of non-ASCII headers are positional (``c8``), so in
    another sample the same SQL name can be a different column.
    """
    for name in names:
        if not name:
            continue
        for c in dataset.columns:
            if name in (c.column_name, c.name):
                return c.column_name
    return None


def _dated(db: Session, dataset: Dataset | None, columns: list[str], labels: bool = False):
    if dataset is None:
        raise CheckError("dataset_required", "Choose a dataset for this monitor")
    if not dataset.date_column:
        raise CheckError("no_date_column", "Set the date column of the dataset first", dataset=dataset.name)
    if labels and not dataset.target_column:
        raise CheckError("no_target", "Set the target column of the dataset first", dataset=dataset.name)
    wanted = [*columns, dataset.date_column] + ([dataset.target_column] if dataset.target_column else [])
    frame = store.read_columns(db, dataset, list(dict.fromkeys(wanted)))
    month = pd.to_datetime(frame[dataset.date_column], errors="coerce").dt.to_period("M").astype("string")
    frame = frame.assign(_month=month).dropna(subset=["_month"]).reset_index(drop=True)
    months = sorted(frame["_month"].unique())
    if len(months) < 2:
        raise CheckError("too_few_months", "The dataset covers fewer than two months", dataset=dataset.name)
    y = store.labels(dataset, frame) if dataset.target_column else pd.Series(float("nan"), index=frame.index)
    return frame, months, y


def _reference(months: list[str], params: dict[str, Any], default: list[str] | None) -> list[str]:
    ref = params.get("reference") or {}
    first_half = months[: max(1, len(months) // 2)]
    if ref.get("start") and ref.get("end"):
        start, end = ref["start"], ref["end"]
    elif default:
        start, end = default
        # A model trained on every month (no out-of-time months) leaves nothing to compare.
        if not [m for m in months if m > end]:
            return first_half
    else:
        return first_half
    chosen = [m for m in months if start <= m <= end]
    if not chosen:
        raise CheckError("bad_reference", "No data in the reference period", start=start, end=end)
    if chosen[-1] == months[-1]:
        raise CheckError("bad_reference", "The reference period must end before the latest month")
    return chosen


def online_version(db: Session, monitor: Monitor) -> ModelVersion:
    version = db.scalar(
        select(ModelVersion).where(ModelVersion.model_id == monitor.model_id, ModelVersion.status == "online")
    )
    if version is None:
        raise CheckError("model_not_online", "The model has no online version", model=monitor.model.code)
    return version


def _model_inputs(dataset: Dataset, result: dict[str, Any]) -> dict[str, str]:
    columns, missing = {}, []
    for f in result["features"]:
        source = resolve(dataset, f.get("header"), f["column"], f["code"])
        if source is None:
            missing.append(f["code"])
        columns[f["column"]] = source
    if missing:
        raise CheckError("missing_columns", "The dataset lacks model inputs", columns=missing)
    return columns


def _scored(db: Session, monitor: Monitor, labels: bool = False, reference: bool = True):
    """The online version's scores on the monitor's dataset; with `reference`, also the months of
    the baseline period (checks that compare with no baseline skip it, and its validation)."""
    version = online_version(db, monitor)
    dataset = monitor.dataset
    if dataset is None:
        raise CheckError("dataset_required", "Choose a dataset for this monitor")
    inputs = _model_inputs(dataset, version.result)
    frame, months, y = _dated(db, dataset, list(inputs.values()), labels=labels)
    x = pd.DataFrame({column: frame[source] for column, source in inputs.items()})
    scored = score_frame(version.result, x)
    trained = version.result.get("evaluation", {}).get("train", {}).get("period")
    default = trained if version.dataset_id == dataset.id else None
    baseline = _reference(months, monitor.params, default) if reference else []
    model = {"code": monitor.model.code, "version": version.version, "version_id": str(version.id)}
    return frame, months, y, scored, baseline, model, version


def score_psi(db: Session, monitor: Monitor) -> Outcome:
    frame, months, y, scored, reference, model, version = _scored(db, monitor)
    bands = metrics.band_codes(scored["score"], version.result["band_cuts"])
    in_ref = frame["_month"].isin(reference)
    series = []
    for m in months:
        part = frame["_month"] == m
        labelled = y[part].dropna()
        series.append(
            {
                "period": m,
                "rows": int(part.sum()),
                "value": _r(metrics.psi(bands[in_ref], bands[part])),
                "mean_score": _r(scored["score"][part].mean(), 1),
                "bad_rate": _r(labelled.mean()) if len(labelled) else None,
                "in_reference": m in reference,
            }
        )
    return Outcome(
        series[-1]["value"],
        {"model": model, "reference": [reference[0], reference[-1]], "period": months[-1], "series": series},
    )


def model_ks(db: Session, monitor: Monitor) -> Outcome:
    frame, months, y, scored, reference, model, _ = _scored(db, monitor, labels=True)
    probability = scored["probability"]

    def discrimination(mask: pd.Series) -> dict[str, Any]:
        labelled = mask & y.notna()
        if y[labelled].nunique() < 2:
            return {"auc": None, "ks": None, "labelled": int(labelled.sum())}
        r = metrics.roc(y[labelled], probability[labelled].to_numpy())
        return {"auc": r["auc"], "ks": r["ks"], "labelled": int(labelled.sum())}

    base = discrimination(frame["_month"].isin(reference))
    if not base["ks"]:
        raise CheckError("no_labels", "The reference period has no usable labels")
    series = []
    for m in months:
        part = frame["_month"] == m
        d = discrimination(part)
        labelled = y[part].dropna()
        series.append(
            {
                "period": m,
                "rows": int(part.sum()),
                "value": d["ks"],
                "auc": d["auc"],
                "ks": d["ks"],
                "labelled": d["labelled"],
                "bad_rate": _r(labelled.mean()) if len(labelled) else None,
                "in_reference": m in reference,
            }
        )
    current = [s for s in series if not s["in_reference"] and s["ks"] is not None]
    if not current:
        raise CheckError("no_labelled_months", "No labelled month after the reference period")
    latest = current[-1]
    return Outcome(
        _r(1 - latest["ks"] / base["ks"]),
        {
            "model": model,
            "reference": [reference[0], reference[-1]],
            "reference_metrics": base,
            "period": latest["period"],
            "auc": latest["auc"],
            "ks": latest["ks"],
            "series": series,
        },
    )


def _indicator_targets(db: Session, monitor: Monitor, dataset: Dataset):
    """What an indicator check covers: the online version's inputs, or the chosen indicators.

    Returns ``(item, column, rule)`` for each indicator found in `dataset`, the skipped ones with
    their reason, and the training months, the default reference on the training sample.
    """
    targets, skipped, default = [], [], None
    ids = monitor.params.get("indicator_ids") or []
    if monitor.model_id and not ids:
        version = online_version(db, monitor)
        trained = version.result.get("evaluation", {}).get("train", {}).get("period")
        default = trained if version.dataset_id == dataset.id else None
        for f in version.result["features"]:
            column = resolve(dataset, f.get("header"), f["column"], f["code"])
            item = {"code": f["code"], "name": f["name"], "name_en": f.get("name_en")}
            if column is None:
                skipped.append({**item, "reason": "missing_column"})
            else:
                targets.append((item, column, binning.Rule.from_dict(f["rule"])))
    else:
        indicators = db.scalars(select(Indicator).where(Indicator.id.in_(ids))).unique().all()
        codes = monitor.params.get("indicator_codes") or {}
        found = {str(ind.id) for ind in indicators}
        for gone in (str(i) for i in ids if str(i) not in found):
            name = codes.get(gone) or f"#{gone[:8]}"
            skipped.append({"code": name, "name": name, "name_en": None, "reason": "deleted"})
        for ind in sorted(indicators, key=lambda i: i.code):
            item = {"code": ind.code, "name": ind.name, "name_en": ind.name_en}
            source = ind.dataset.columns if ind.dataset else []
            header = next((c.name for c in source if c.column_name == ind.column_name), None)
            column = resolve(dataset, header, ind.column_name, ind.code)
            if column is None:
                skipped.append({**item, "reason": "missing_column"})
            elif ind.default_scheme is None:
                skipped.append({**item, "reason": "no_scheme"})
            else:
                targets.append((item, column, binning.Rule.from_dict(ind.default_scheme.rule)))
    if not targets:
        raise CheckError(
            "no_indicators", "None of the indicators can be checked on this dataset", skipped=skipped
        )
    return targets, skipped, default


def indicator_psi(db: Session, monitor: Monitor) -> Outcome:
    dataset = monitor.dataset
    if dataset is None:
        raise CheckError("dataset_required", "Choose a dataset for this monitor")
    targets, skipped, default = _indicator_targets(db, monitor, dataset)
    frame, months, _ = _dated(db, dataset, [column for _, column, _ in targets])
    reference = _reference(months, monitor.params, default)
    in_ref = frame["_month"].isin(reference)
    parts = {m: frame["_month"] == m for m in months}
    rows = []
    for item, column, rule in targets:
        groups = rule.assign(frame[column])
        values = [_r(binning.psi_table_value(groups[in_ref], groups[parts[m]])) for m in months]
        rows.append({**item, "values": values, "latest": values[-1]})
    rows.sort(key=lambda r: -(r["latest"] or 0))
    worst = rows[0]
    series = [
        {
            "period": m,
            "rows": int(parts[m].sum()),
            "value": _r(max((r["values"][i] or 0) for r in rows)),
            "in_reference": m in reference,
        }
        for i, m in enumerate(months)
    ]
    return Outcome(
        worst["latest"],
        {
            "reference": [reference[0], reference[-1]],
            "period": months[-1],
            "indicators": rows,
            "worst": {k: worst[k] for k in ("code", "name", "name_en")} | {"value": worst["latest"]},
            "skipped": skipped,
            "series": series,
        },
    )


def _iv(groups: pd.DataFrame, y: pd.Series, mask: pd.Series) -> pd.Series:
    """The information value of each column of `groups` on the known outcomes of the `mask` rows."""
    rows = groups[mask]
    return information_table(rows, y[mask], pd.Series("all", index=rows.index)).iloc[0]


def indicator_iv(db: Session, monitor: Monitor) -> Outcome:
    """How much of the reference IV each indicator keeps on recent outcomes.

    The groups are the indicator's binning; their WOE is estimated again on each window, so the IV
    says how well the bins still separate good from bad. Each month's window pools the last
    ``window_months`` months with outcomes up to it, since one month is too few for a stable IV;
    months without a full window are left blank. IV is biased upward on small samples, so the
    reference IV is the mean over the full windows inside the reference period, the same size as
    the current one; only a reference shorter than one window is pooled whole. Just after the
    reference period the current window still holds reference months, which makes the check slower
    to react there rather than noisy. The headline is the largest relative drop of the latest
    window. Indicators below ``min_iv`` in the reference period are not checked: relative changes
    of a weak variable are noise.
    """
    dataset = monitor.dataset
    if dataset is None:
        raise CheckError("dataset_required", "Choose a dataset for this monitor")
    targets, skipped, default = _indicator_targets(db, monitor, dataset)
    frame, months, y = _dated(db, dataset, [column for _, column, _ in targets], labels=True)
    known = y.notna()
    # Months whose outcomes are not known yet can be neither the reference nor checked.
    labelled = sorted(frame.loc[known, "_month"].unique())
    if len(labelled) < 2:
        raise CheckError("no_labelled_months", "Fewer than two months have known outcomes")
    try:
        reference = _reference(labelled, monitor.params, default)
    except CheckError as error:
        if error.code == "bad_reference" and not error.detail:  # it ends at the last labelled month
            raise CheckError("no_labelled_months", "No labelled month after the reference period") from error
        raise
    after = [m for m in labelled if m > reference[-1]]
    if not after:
        raise CheckError("no_labelled_months", "No labelled month after the reference period")
    window = int(monitor.params.get("window_months") or 3)
    floor = monitor.params.get("min_iv")
    floor = 0.1 if floor is None else float(floor)
    groups = pd.DataFrame({str(n): rule.assign(frame[column]) for n, (_, column, rule) in enumerate(targets)})

    def span(month: str) -> list[str]:
        return [m for m in labelled if m <= month][-window:]

    # The IV of every full window, and of the latest one even when the sample is shorter.
    windows: dict[str, tuple[list[str], pd.Series]] = {}
    for m in labelled:
        months_in = span(m)
        if len(months_in) == window or m == after[-1]:
            windows[m] = (months_in, _iv(groups, y, frame["_month"].isin(months_in)))
    inside = [
        iv
        for months_in, iv in windows.values()
        if len(months_in) == window and reference[0] <= months_in[0] and months_in[-1] <= reference[-1]
    ]
    base = (
        pd.concat(inside, axis=1).mean(axis=1) if inside else _iv(groups, y, frame["_month"].isin(reference))
    )
    if base.isna().all():
        raise CheckError("no_labels", "The reference period has no usable labels")

    checked = []
    for n, (item, _, _) in enumerate(targets):
        ref = base[str(n)]
        if pd.isna(ref) or ref <= 0 or ref < floor:
            skipped.append({**item, "reason": "low_iv", "reference": _r(ref)})
        else:
            checked.append(n)
    if not checked:
        raise CheckError(
            "weak_indicators",
            "No indicator reaches the minimum IV in the reference period",
            min_iv=floor,
            skipped=skipped,
        )

    values: dict[int, list[float | None]] = {n: [] for n in checked}
    series = []
    for m in months:
        part = frame["_month"] == m
        labels = y[part].dropna()
        entry: dict[str, Any] = {
            "period": m,
            "rows": int(part.sum()),
            "labelled": int(len(labels)),
            "bad_rate": _r(labels.mean()) if len(labels) else None,
            "in_reference": m in reference,
            "value": None,
        }
        if m in windows:
            months_in, iv = windows[m]
            drops = [1 - iv[str(n)] / base[str(n)] for n in checked if pd.notna(iv[str(n)])]
            entry |= {"value": _r(max(drops)) if drops else None, "window": [months_in[0], months_in[-1]]}
            for n in checked:
                values[n].append(_r(iv[str(n)]))
        else:
            for n in checked:
                values[n].append(None)
        series.append(entry)

    current, latest = windows[after[-1]]
    rows = []
    for n in checked:
        item, ref, now = targets[n][0], base[str(n)], latest[str(n)]
        drop = _r(1 - now / ref) if pd.notna(now) else None
        # How far the IV moved between reference windows, to judge the drop against.
        spread = [iv[str(n)] for iv in inside if pd.notna(iv[str(n)])]
        rows.append(
            {
                **item,
                "reference": _r(ref),
                "reference_range": [_r(min(spread)), _r(max(spread))] if len(spread) > 1 else None,
                "current": _r(now),
                "drop": drop,
                "values": values[n],
            }
        )
    rows.sort(key=lambda r: -(r["drop"] if r["drop"] is not None else -1e9))
    worst = rows[0]
    return Outcome(
        worst["drop"],
        {
            "reference": [reference[0], reference[-1]],
            "reference_windows": len(inside),
            "period": current[-1],
            "window": [current[0], current[-1]],
            "window_size": len(current),
            "window_months": window,
            "min_iv": floor,
            "indicators": rows,
            "worst": {k: worst[k] for k in ("code", "name", "name_en", "reference", "current")}
            | {"value": worst["drop"]},
            "skipped": skipped,
            "series": series,
        },
    )


# ---- Decision logs ---------------------------------------------------------------------------


def _windows(monitor: Monitor, now: datetime):
    window = int(monitor.params.get("window_days", 7))
    baseline = int(monitor.params.get("baseline_days", 30))
    current_start = now - timedelta(days=window)
    return window, baseline, current_start, current_start - timedelta(days=baseline)


def _local_period(start: datetime, end: datetime) -> str:
    """The window as local dates, matching the daily series."""
    tz = zone()
    return f"{start.astimezone(tz).date().isoformat()}/{end.astimezone(tz).date().isoformat()}"


def _counts(db: Session, code: str, start: datetime, end: datetime) -> dict[str, int]:
    rows = db.execute(
        select(DecisionLog.decision, func.count())
        .where(
            DecisionLog.strategy_code == code, DecisionLog.created_at >= start, DecisionLog.created_at < end
        )
        .group_by(DecisionLog.decision)
    ).all()
    counts = {"pass": 0, "review": 0, "reject": 0} | {d: int(n) for d, n in rows}
    counts["total"] = sum(counts[d] for d in ("pass", "review", "reject"))
    return counts


def _enough(monitor: Monitor, current: dict, baseline: dict) -> None:
    need = int(monitor.params.get("min_requests", 30))
    if current["total"] < need or baseline["total"] < need:
        raise CheckError(
            "too_few_requests",
            "Too few decisions to compare",
            current=current["total"],
            baseline=baseline["total"],
            minimum=need,
        )


def approval_rate(db: Session, monitor: Monitor, now: datetime | None = None) -> Outcome:
    now = now or datetime.now(UTC)
    code = monitor.strategy.code
    window, baseline_days, current_start, baseline_start = _windows(monitor, now)
    current = _counts(db, code, current_start, now)
    baseline = _counts(db, code, baseline_start, current_start)
    _enough(monitor, current, baseline)
    for c in (current, baseline):
        c["rate"] = _r(c["pass"] / c["total"])
    tz = zone().key
    day = func.date(func.timezone(tz, DecisionLog.created_at))
    rows = db.execute(
        select(day, DecisionLog.decision, func.count())
        .where(
            DecisionLog.strategy_code == code,
            DecisionLog.created_at >= baseline_start,
            DecisionLog.created_at < now,
        )
        .group_by(day, DecisionLog.decision)
    ).all()
    days: dict[str, dict[str, int]] = {}
    for d, decision, n in rows:
        days.setdefault(d.isoformat(), {"pass": 0, "review": 0, "reject": 0})[decision] = int(n)
    current_day = current_start.astimezone(zone()).date().isoformat()
    series = []
    for d in sorted(days):
        c = days[d]
        total = c["pass"] + c["review"] + c["reject"]
        series.append(
            {
                "period": d,
                "rows": total,
                "value": _r(c["pass"] / total) if total else None,
                **c,
                "in_reference": d < current_day,
            }
        )
    return Outcome(
        _r(current["rate"] - baseline["rate"]),
        {
            "strategy": {"code": code},
            "window_days": window,
            "baseline_days": baseline_days,
            "current": current,
            "baseline": baseline,
            "period": _local_period(current_start, now),
            "series": series,
        },
    )


def rule_hit_rate(db: Session, monitor: Monitor, now: datetime | None = None) -> Outcome:
    now = now or datetime.now(UTC)
    code = monitor.strategy.code
    version = db.scalar(
        select(StrategyVersion).where(
            StrategyVersion.strategy_id == monitor.strategy_id, StrategyVersion.status == "online"
        )
    )
    if version is None:
        raise CheckError("strategy_not_online", "The strategy has no online version", strategy=code)
    rules = [r for r in Definition.model_validate(version.definition).rules if r.enabled]
    window, baseline_days, current_start, baseline_start = _windows(monitor, now)
    current, baseline = (
        _counts(db, code, current_start, now),
        _counts(db, code, baseline_start, current_start),
    )
    _enough(monitor, current, baseline)

    def hits(start: datetime, end: datetime) -> dict[str, int]:
        expanded = (
            select(func.jsonb_array_elements_text(DecisionLog.hit_rules).label("code"))
            .where(
                DecisionLog.strategy_code == code,
                DecisionLog.created_at >= start,
                DecisionLog.created_at < end,
            )
            .subquery()
        )
        rows = db.execute(select(expanded.c.code, func.count()).group_by(expanded.c.code)).all()
        return {c: int(n) for c, n in rows}

    now_hits, base_hits = hits(current_start, now), hits(baseline_start, current_start)
    rows = []
    for rule in rules:
        cur = now_hits.get(rule.code, 0) / current["total"]
        base = base_hits.get(rule.code, 0) / baseline["total"]
        rows.append(
            {
                "code": rule.code,
                "name": rule.name,
                "name_en": rule.name_en,
                "decision": rule.decision,
                "current": _r(cur),
                "baseline": _r(base),
                "shift": _r(cur - base),
            }
        )
    if not rows:
        raise CheckError("empty_strategy", "The online version has no enabled rules")
    worst = max(rows, key=lambda r: abs(r["shift"] or 0))
    return Outcome(
        worst["shift"],
        {
            "strategy": {"code": code, "version": version.version},
            "window_days": window,
            "baseline_days": baseline_days,
            "current_total": current["total"],
            "baseline_total": baseline["total"],
            "period": _local_period(current_start, now),
            "rules": rows,
            "worst": {k: worst[k] for k in ("code", "name", "name_en", "decision")}
            | {"value": worst["shift"]},
        },
    )


def calibration(db: Session, monitor: Monitor) -> Outcome:
    """Whether the online version's PDs still match the bads that happen.

    Each month's window pools the last ``window_months`` labelled months up to it, as the IV check
    does, since one month holds too few bads. The headline is the latest window's actual bads over
    the bads its PDs expected, minus 1: +0.25 means a quarter more bads than predicted, the model
    underestimates risk; negative means it overestimates. The detail adds the window's
    master-scale grades, each grade's PD tested against its bad rate (Jeffreys), and the
    Hosmer-Lemeshow test of the grades together.
    """
    frame, months, y, scored, _, model, _ = _scored(db, monitor, labels=True, reference=False)
    known = y.notna()
    labelled = sorted(frame.loc[known, "_month"].unique())
    if not labelled:
        raise CheckError("no_labels", "The dataset has no known outcomes")
    window = int(monitor.params.get("window_months") or 3)
    probability = scored["probability"]

    def span(month: str) -> list[str]:
        return [m for m in labelled if m <= month][-window:]

    def totals(rows: pd.Series) -> dict[str, Any]:
        actual, expected = float(y[rows].sum()), float(probability[rows].sum())
        return {
            "labelled": int(rows.sum()),
            "actual": int(actual),
            "expected": _r(expected, 2),
            "bad_rate": _r(actual / rows.sum()) if rows.sum() else None,
            "mean_pd": _r(probability[rows].mean()) if rows.sum() else None,
            "value": _r(actual / expected - 1) if expected > 0 else None,
        }

    series = []
    for m in months:
        part = frame["_month"] == m
        entry: dict[str, Any] = {"period": m, "rows": int(part.sum()), "value": None}
        months_in = span(m) if m in labelled else []
        # The first months of a sample have short windows; leave them out unless nothing longer exists.
        if months_in and (len(months_in) == window or m == labelled[-1]):
            entry |= totals(frame["_month"].isin(months_in) & known)
            entry["window"] = [months_in[0], months_in[-1]]
        series.append(entry)

    current = span(labelled[-1])
    rows = frame["_month"].isin(current) & known
    latest = totals(rows)
    table = grades.grade_table(probability[rows], y[rows].astype(int))
    return Outcome(
        latest["value"],
        {
            "model": model,
            "period": current[-1],
            "window": [current[0], current[-1]],
            "window_months": window,
            **latest,
            "grades": table,
            "hosmer_lemeshow": grades.hosmer_lemeshow_test(table),
            "series": series,
        },
    )


CHECKS = {
    "indicator_psi": indicator_psi,
    "indicator_iv": indicator_iv,
    "score_psi": score_psi,
    "model_ks": model_ks,
    "calibration": calibration,
    "approval_rate": approval_rate,
    "rule_hit_rate": rule_hit_rate,
}
