"""One binning interface over kivi's edge-fitting functions.

``fit`` turns a feature, its binary target and a :class:`BinSpec` into a frozen
:class:`Rule`; ``Rule.assign`` maps any sample to stable group codes, so the
same rule bins the reference data, later months and other datasets. Groups are
coded ``b<i>`` for intervals, ``s<i>`` for special values, ``c:<level>`` for
categories, ``other`` for merged rare levels and ``missing``. An ordinal rule
codes each group of adjacent levels ``c:<label>`` with kivi's group label and
keeps the groups in level order; the levels left out of its order keep a group
each, reported as special values. Category rules may also name special labels
(such as "unknown") that keep a group each, and any rule may send missing values
to the group of a given value (``missing_as``), as kivi's ``fit_spec(missing=)``
does: the groups are fitted without the missing values, which then count there.
"""

import math
import warnings
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
import pandas as pd
from kivi.binning import (
    bin_edges,
    chimerge_edges,
    chimerge_groups,
    cut,
    ks_edges,
    monotonic_edges,
    optimal_edges,
    ordinal_groups,
    tree_edges,
)
from kivi.stability import psi_table
from kivi.woe import woe_table
from pydantic import BaseModel, Field, model_validator

Method = Literal[
    "quantile",
    "uniform",
    "chimerge",
    "tree",
    "monotonic",
    "optimal",
    "ks",
    "manual",
    "category",
    "risk_groups",
    "ordinal",
]
NUMERIC_METHODS = ("quantile", "uniform", "chimerge", "tree", "monotonic", "optimal", "ks", "manual")
CATEGORY_METHODS = ("category", "risk_groups", "ordinal")
SUPERVISED = ("chimerge", "tree", "monotonic", "optimal", "ks")
# The WOE shapes kivi's optimal_edges and ordinal_groups can impose; monotonic_edges takes the first three.
Trend = Literal["auto", "increasing", "decreasing", "u_shaped", "inverted_u", "any"]
MAX_CATEGORIES = 60
MAX_SPECIAL_LABELS = 20


class BinningError(ValueError):
    """A spec that cannot be applied to the data (reported to the user)."""

    def __init__(self, code: str, message: str, **detail: Any):
        super().__init__(message)
        self.code, self.detail = code, detail


class BinSpec(BaseModel):
    method: Method = "quantile"
    bins: int = Field(5, ge=2, le=20, description="Requested or maximum number of bins")
    cuts: list[float] = Field(default_factory=list, description="Interior cut points for manual")
    special: list[float] = Field(default_factory=list, description="Codes that each form their own bin")
    min_bin_share: float = Field(0.05, ge=0, le=0.5, description="Tree leaf share; rare category share")
    direction: Trend = "auto"
    alpha: float | None = Field(0.05, gt=0, lt=1)
    order: list[str] = Field(
        default_factory=list,
        description="Ordinal: levels from first to last; observed levels left out keep a bin each",
    )
    special_labels: list[str] = Field(
        default_factory=list, description="Category and risk grouping: labels that keep a bin each"
    )
    missing_as: float | str | None = Field(
        None, description="Missing values join the bin of this value instead of a bin of their own"
    )

    @model_validator(mode="after")
    def _manual_cuts(self) -> "BinSpec":
        finite = sorted({float(c) for c in self.cuts if math.isfinite(c)})
        if self.method == "manual" and not finite:
            raise ValueError("manual binning needs at least one cut point")
        self.cuts = finite
        self.special = sorted({float(v) for v in self.special if math.isfinite(v)})
        if self.method == "monotonic" and self.direction not in ("auto", "increasing", "decreasing"):
            raise ValueError("monotonic binning takes the direction auto, increasing or decreasing")
        if self.method in ("category", "risk_groups"):
            labels = list(dict.fromkeys(s.strip() for s in self.special_labels if s.strip()))
            if len(labels) > MAX_SPECIAL_LABELS:
                raise ValueError(f"at most {MAX_SPECIAL_LABELS} special labels")
            self.special_labels = labels
        else:
            self.special_labels = []
        if isinstance(self.missing_as, str):
            self.missing_as = self.missing_as.strip() or None
        if isinstance(self.missing_as, float) and not math.isfinite(self.missing_as):
            raise ValueError("missing values must join the bin of a finite number")
        if self.method == "ordinal":
            if len(self.order) < 2:
                raise ValueError("ordinal binning needs at least two levels in order")
            if len(self.order) > MAX_CATEGORIES:
                raise ValueError(f"the order lists more than {MAX_CATEGORIES} levels")
            if len(set(self.order)) < len(self.order):
                raise ValueError("the order lists a level more than once")
        else:
            self.order = []
        return self


@dataclass
class Rule:
    kind: Literal["numeric", "category"]
    cuts: list[float] = field(default_factory=list)
    special: list[float] = field(default_factory=list)
    levels: dict[str, str] = field(default_factory=dict)  # category level -> group code
    groups: list[str] = field(default_factory=list)  # ordinal: group codes in level order
    special_levels: list[str] = field(default_factory=list)  # category labels kept as special groups
    missing_as: float | str | None = None  # missing values take this value's group

    def to_dict(self) -> dict[str, Any]:
        # Keys absent from older rules are written only when used, so those rules round-trip unchanged.
        data = {"kind": self.kind, "cuts": self.cuts, "special": self.special, "levels": self.levels}
        if self.groups:
            data["groups"] = self.groups
        if self.special_levels:
            data["special_levels"] = self.special_levels
        if self.missing_as is not None:
            data["missing_as"] = self.missing_as
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Rule":
        return cls(
            data["kind"],
            list(data.get("cuts", [])),
            list(data.get("special", [])),
            dict(data.get("levels", {})),
            list(data.get("groups", [])),
            list(data.get("special_levels", [])),
            data.get("missing_as"),
        )

    def assign(self, values: pd.Series) -> pd.Series:
        if self.kind == "category":
            text = values.astype("string")
            if self.missing_as is not None:
                text = text.fillna(str(self.missing_as))
            groups = text.map(lambda v: self.levels.get(v, "other") if v is not pd.NA else "missing")
            return groups.fillna("missing").astype(str)
        numbers = pd.to_numeric(values, errors="coerce")
        if self.missing_as is not None:
            numbers = numbers.fillna(float(self.missing_as))
        edges = [-np.inf, *self.cuts, np.inf]
        grouped = cut(numbers, edges, special=self.special or None)
        codes = np.asarray(pd.Series(grouped).cat.codes)
        n_special = len(self.special)
        labels = np.where(
            codes < 0,
            "missing",
            np.where(
                codes < n_special,
                np.char.add("s", codes.astype(str)),
                np.char.add("b", (codes - n_special).astype(str)),
            ),
        )
        return pd.Series(labels, index=values.index)

    def describe(self, code: str) -> dict[str, Any]:
        """Bounds or label of one group code, for the client to render."""
        if code == "missing":
            return {"kind": "missing"}
        if code == "other":
            return {"kind": "other"}
        if code.startswith("c:"):
            # Special labels, and the levels an ordinal rule leaves out of its order, keep a group each.
            special = code[2:] in self.special_levels or (self.groups and code not in self.groups)
            return {"kind": "special" if special else "category", "value": code[2:]}
        if code.startswith("s"):
            return {"kind": "special", "value": self.special[int(code[1:])]}
        i = int(code[1:])
        edges = [None, *self.cuts, None]
        return {"kind": "interval", "lower": edges[i], "upper": edges[i + 1]}

    def order(self, codes: list[str]) -> list[str]:
        if self.groups:
            position = {code: i for i, code in enumerate(self.groups)}
            tail = {"other": 2, "missing": 3}

            def ordinal_key(c: str):
                return (0, position[c], "") if c in position else (tail.get(c, 1), 0, c)

            return sorted(codes, key=ordinal_key)
        rank = {"s": 0, "b": 1, "c": 1, "o": 2, "m": 3}

        def key(c: str):
            if c.startswith(("b", "s")) and c[1:].isdigit():
                return (rank[c[0]], int(c[1:]), "")
            return (rank.get(c[0], 2), 0, c)

        return sorted(codes, key=key)


def _trend(woe: np.ndarray) -> str:
    signs = np.sign(np.diff(woe))
    signs = signs[signs != 0]
    if not len(signs):
        return "flat"
    changes = np.count_nonzero(np.diff(signs))
    if changes == 0:
        return "increasing" if signs[0] > 0 else "decreasing"
    return ("peak" if signs[0] > 0 else "valley") if changes == 1 else "irregular"


def iv_level(iv: float) -> str:
    return (
        "useless"
        if iv < 0.02
        else "weak"
        if iv < 0.1
        else "medium"
        if iv < 0.3
        else "strong"
        if iv < 0.5
        else "suspicious"
    )


def _finite(value: float | None, digits: int = 6) -> float | None:
    return None if value is None or not np.isfinite(value) else round(float(value), digits)


def fit(values: pd.Series, target: pd.Series, spec: BinSpec, kind: str) -> tuple[Rule, list[str]]:
    """Fit a rule on labelled reference values; returns the rule and kivi's warnings.

    Missing values are left out of the fit; with ``spec.missing_as`` the rule then sends them to
    that value's group.
    """
    if spec.method in ("ordinal", "risk_groups") and kind != "category":
        raise BinningError("method_mismatch", "Use a numeric method for a numeric indicator")
    if spec.method == "ordinal":
        rule, notes = _fit_ordinal(values, target, spec)
    elif kind == "category" or spec.method in ("category", "risk_groups"):
        rule, notes = _fit_category(values, target, spec)
    else:
        rule, notes = _fit_numeric(values, target, spec)
    if spec.missing_as is not None:
        rule.missing_as = _missing_as(rule, spec.missing_as)
    return rule, notes


def _missing_as(rule: Rule, value: float | str) -> float | str:
    """The value whose group missing values join: a finite number, or a category label.

    A label the rule doesn't group (one seen only in unlabelled rows, or absent from a training
    split) sends missing values where that label goes, to ``other``, as an unseen value would.
    """
    if rule.kind == "numeric":
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = math.nan
        if not math.isfinite(number):
            raise BinningError("missing_as_invalid", "Missing values need a finite number", value=value)
        return number
    # A whole number sent as a JSON number names the label "1", not "1.0".
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def _categories(values: pd.Series) -> pd.Series:
    """The observed labels of a category column, refusing columns with too many."""
    text = values.astype("string").dropna()
    if text.empty:
        raise BinningError("no_observations", "The column has no observed values")
    count = text.nunique()
    if count > MAX_CATEGORIES:
        raise BinningError(
            "too_many_categories",
            "Too many distinct values for category binning",
            count=int(count),
            limit=MAX_CATEGORIES,
        )
    return text


def _fit_category(values: pd.Series, target: pd.Series, spec: BinSpec) -> tuple[Rule, list[str]]:
    """Rare levels merged into ``other``, or levels merged by risk with kivi's ``chimerge_groups``.

    Special labels that occur keep a group each and are left out of the merging.
    """
    text = _categories(values)
    present = set(text)
    specials = [label for label in spec.special_labels if label in present]
    rest = text[~text.isin(specials)]
    if spec.method == "risk_groups":
        if rest.nunique() < 2:
            raise BinningError("binning_failed", "Risk grouping needs at least two ordinary values")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                mapping = chimerge_groups(
                    values.astype("string"),
                    target,
                    max_groups=spec.bins,
                    alpha=spec.alpha,
                    min_group_share=spec.min_bin_share,
                    special=specials or None,
                )
            except ValueError as error:
                raise BinningError("binning_failed", str(error)) from error
        levels = {str(level): f"c:{group}" for level, group in mapping.items()}
        return Rule("category", levels=levels, special_levels=specials), [str(w.message) for w in caught]
    shares = rest.value_counts(normalize=True)
    keep = shares[shares >= spec.min_bin_share].index
    if len(keep) < 2:
        keep = shares.index[: max(2, len(keep))]
    levels = {str(level): f"c:{level}" if level in keep else "other" for level in shares.index}
    levels |= {label: f"c:{label}" for label in specials}
    return Rule("category", levels=levels, special_levels=specials), []


def _fit_numeric(values: pd.Series, target: pd.Series, spec: BinSpec) -> tuple[Rule, list[str]]:
    notes: list[str] = []

    numbers = pd.to_numeric(values, errors="coerce")
    observed = numbers[~numbers.isin(spec.special)].dropna()
    if observed.empty:
        raise BinningError("no_observations", "The column has no observed numeric values")
    special = spec.special or None
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            if spec.method in ("quantile", "uniform"):
                edges = bin_edges(numbers.dropna(), spec.bins, method=spec.method, special=special)
            elif spec.method == "chimerge":
                edges = chimerge_edges(numbers, target, max_bins=spec.bins, alpha=spec.alpha, special=special)
            elif spec.method == "tree":
                edges = tree_edges(
                    numbers, target, max_bins=spec.bins, min_bin_share=spec.min_bin_share, special=special
                )
            elif spec.method == "monotonic":
                edges = monotonic_edges(
                    numbers, target, max_bins=spec.bins, direction=spec.direction, special=special
                )
            elif spec.method == "optimal":
                edges = optimal_edges(
                    numbers,
                    target,
                    max_bins=spec.bins,
                    min_bin_share=spec.min_bin_share,
                    trend=spec.direction,
                    special=special,
                )
            elif spec.method == "ks":
                edges = ks_edges(
                    numbers, target, max_bins=spec.bins, min_bin_share=spec.min_bin_share, special=special
                )
            else:
                edges = np.array([-np.inf, *spec.cuts, np.inf])
        except ValueError as error:
            raise BinningError("binning_failed", str(error)) from error
    notes.extend(str(w.message) for w in caught)
    cuts = [float(e) for e in np.asarray(edges)[1:-1]]
    return Rule("numeric", cuts=cuts, special=list(spec.special)), notes


def _fit_ordinal(values: pd.Series, target: pd.Series, spec: BinSpec) -> tuple[Rule, list[str]]:
    """Join adjacent levels of `spec.order` with kivi's ``ordinal_groups``; other levels keep a group each."""
    text = values.astype("string")
    counts = text.dropna().value_counts()
    if counts.empty:
        raise BinningError("no_observations", "The column has no observed values")
    if len(counts) > MAX_CATEGORIES:
        raise BinningError(
            "too_many_categories",
            "Too many distinct values for category binning",
            count=int(len(counts)),
            limit=MAX_CATEGORIES,
        )
    order = list(spec.order)
    if sum(level in counts.index for level in order) < 2:
        raise BinningError("ordinal_levels", "At least two levels of the order must occur in the data")
    listed = set(order)
    left_out = sorted((str(level) for level in counts.index if level not in listed), key=lambda v: -counts[v])
    # Left-out levels are categories too, or pandas would turn them into missing values.
    ordered = pd.Series(pd.Categorical(text, categories=order + left_out, ordered=True), index=values.index)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            mapping = ordinal_groups(
                ordered,
                target,
                max_groups=spec.bins,
                min_group_share=spec.min_bin_share,
                trend=spec.direction,
                special=left_out or None,
            )
        except ValueError as error:
            raise BinningError("binning_failed", str(error)) from error
    levels = {str(level): f"c:{group}" for level, group in mapping.items()}
    groups = list(dict.fromkeys(levels[level] for level in order))
    return Rule("category", levels=levels, groups=groups), [str(w.message) for w in caught]


def observed_levels(values: pd.Series) -> list[dict[str, Any]]:
    """The distinct values of a category column with their counts, for ordering by hand.

    Pass every row, labelled or not: a level can only be ordered if it is listed.
    """
    counts = values.astype("string").dropna().value_counts()
    if len(counts) > MAX_CATEGORIES:
        return []
    return [{"value": str(level), "count": int(n)} for level, n in counts.items()]


def report(rule: Rule, values: pd.Series, target: pd.Series) -> dict[str, Any]:
    """Bin table with kivi's WOE and IV for labelled observations."""
    groups = rule.assign(values)
    table = woe_table(groups, target)
    total = int((table.event + table.non_event).sum())
    # The group that missing values join, marked so the bin table can say so.
    joined = rule.assign(pd.Series([None], dtype=object)).iloc[0] if rule.missing_as is not None else None
    rows = []
    for code in rule.order([str(c) for c in table.index]):
        row = table.loc[code]
        count = int(row.event + row.non_event)
        rows.append(
            {
                "code": code,
                **rule.describe(code),
                "count": count,
                "share": _finite(count / total),
                "bad": int(row.event),
                "good": int(row.non_event),
                "bad_rate": _finite(row.event / count if count else None),
                "woe": _finite(row.woe),
                "iv": _finite(row.iv),
            }
            | ({"with_missing": True} if code == joined else {})
        )
    if rule.kind == "numeric":
        trend = _trend(np.array([r["woe"] for r in rows if r["kind"] == "interval"]))
    elif rule.groups:
        trend = _trend(np.array([r["woe"] for r in rows if r["code"] in rule.groups]))
    else:
        trend = "unordered"
    iv = float(sum(r["iv"] or 0 for r in rows))
    return {
        "bins": rows,
        "iv": _finite(iv),
        "level": iv_level(iv),
        "trend": trend,
        "missing_rate": _finite(float(values.isna().mean())),
        "rows": total,
        "bad_rate": _finite(float(target.mean())),
    }


def psi(rule: Rule, reference: pd.Series, current: pd.Series) -> float:
    return float(psi_table(rule.assign(reference), rule.assign(current)).psi.sum())


def psi_table_value(reference: pd.Series, current: pd.Series) -> float:
    """PSI between two samples that are already assigned to group codes."""
    return float(psi_table(reference.reset_index(drop=True), current.reset_index(drop=True)).psi.sum())
