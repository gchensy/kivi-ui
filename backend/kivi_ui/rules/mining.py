"""Rule mining: single-threshold rule candidates from a labelled sample, with kivi.rules.

`kivi.rules.rule_candidates` searches each numeric column for a cut point whose risky side
has a high bad rate. Each candidate is measured against the version's current decisions
(what it would newly reject, with `kivi.rules.rule_set_table`) and converted into the rule
language, so the editor, backtests and the decision API treat it like any hand-written rule.

A column's special codes (``-999`` for "no record") are not amounts: kivi leaves them out of
the fit and out of every hit, and a rule whose risky side holds a code says ``not_in`` for it,
so it hits in the engine exactly the rows kivi counted.
"""

import re
from collections.abc import Iterable
from typing import Any

import numpy as np
import pandas as pd
from kivi.rules import apply_rules, rule_candidates, rule_set_table

from .engine import Evaluation

OPS = {">": "gt", "<=": "le"}
SIGNS = {"gt": ">", "le": "≤"}
EXISTING = "__existing__"


class MiningError(ValueError):
    def __init__(self, code: str, message: str, **detail: Any):
        super().__init__(message)
        self.code, self.detail = code, detail


def format_threshold(value: float) -> str:
    """7.0 -> "7", 0.842 -> "0.842", 1e6 -> "1000000", -1e-7 -> "-0.0000001".

    No exponent, and six significant digits, so a tiny threshold is never shown as "-0".
    """
    if float(value).is_integer():
        return str(int(value))
    return np.format_float_positional(float(value), precision=6, unique=True, fractional=False, trim="-")


def rule_fields(columns: list[tuple[str, str]]) -> dict[str, str]:
    """The field each column goes by in a rule, from (SQL name, header) pairs: the header.

    A sanitized name like ``c1`` is positional, so a rule on it would read another column of
    another dataset, and a request never sends it. The header is what the decision API receives
    and what backtests alias. The SQL name stays when the header cannot be a field on its own:
    it is another column's SQL name, has surrounding spaces, is too long or reads as a model output.
    """
    sql_names = {name for name, _ in columns}
    fields = {}
    for name, header in columns:
        usable = (
            bool(header)
            and header == header.strip()
            and len(header) <= 128
            and header not in sql_names - {name}
            and not header.lower().startswith("model:")
        )
        fields[name] = header if usable else name
    return fields


def reason_code(field: str, op: str) -> str:
    """inquiries_6m + gt -> INQUIRIES_6M_HIGH; a field without ASCII letters -> MINED_LOW."""
    stem = re.sub(r"[^A-Z0-9]+", "_", field.upper()).strip("_")[:58] or "MINED"
    return f"{stem}_{'HIGH' if op == 'gt' else 'LOW'}"


def _exact(value: float) -> float | int:
    """An integral float as an int, so a rule reads ``25`` and ``-999`` rather than ``25.0``."""
    value = float(value)
    return int(value) if value.is_integer() else value


def risky_codes(operator: str, threshold: float, special: Iterable[float] = ()) -> list[float]:
    """The special codes on the side of the threshold that the rule hits, lowest first."""
    side = (lambda code: code > threshold) if operator == ">" else (lambda code: code <= threshold)
    return sorted({float(code) for code in special if side(float(code))})


def candidate_rule(
    field: str,
    operator: str,
    threshold: float,
    label: str | None = None,
    label_en: str | None = None,
    special: Iterable[float] = (),
) -> dict[str, Any]:
    """A rule-language rule, without its code, for ``field <operator> threshold``.

    ``>`` becomes ``gt`` and ``<=`` becomes ``le``; missing values hit neither, as in kivi.
    The threshold is kept exact (an integral float becomes an int) so the rule hits exactly the
    rows the candidate counted; only the names round it for display. Special codes on the risky
    side, like ``-999`` under ``le 3``, are left out with a ``not_in`` condition, as kivi left
    them out of the hits; codes on the other side cannot hit and are not named.
    """
    if operator not in OPS:
        raise MiningError("bad_operator", f"Unknown operator {operator}", operator=operator)
    op = OPS[operator]
    shown = f"{SIGNS[op]} {format_threshold(threshold)}"
    items: list[dict[str, Any]] = [{"field": field, "op": op, "value": _exact(threshold)}]
    if codes := risky_codes(operator, threshold, special):
        items.append({"field": field, "op": "not_in", "value": [_exact(code) for code in codes]})
    return {
        "name": f"{label or field} {shown}"[:128],
        "name_en": f"{label_en or label or field} {shown}"[:128],
        "enabled": True,
        "decision": "reject",
        "terminal": False,
        "reason": reason_code(field, op),
        "when": {"mode": "all", "items": items},
    }


def searchable(
    frame: pd.DataFrame, y: pd.Series, columns: list[str], special: dict[str, list[float]] | None = None
) -> tuple[list[str], list[tuple[str, str]]]:
    """Columns that kivi can fit, and the others with the reason.

    kivi refuses infinite values in any row, labelled or not, so such a column is ``infinite``;
    one whose labelled rows lack goods or bads once missing values and special codes are left
    out, as kivi leaves them out of the fit, is ``one_class``.
    """
    known = y.notna()
    special = special or {}
    kept, skipped = [], []
    for column in columns:
        x = pd.to_numeric(frame[column], errors="coerce")
        if np.isinf(x).any():  # special codes are finite, so they never excuse an infinity
            skipped.append((column, "infinite"))
        elif y[known & x.notna() & ~x.isin(special.get(column, []))].nunique() < 2:
            skipped.append((column, "one_class"))
        else:
            kept.append(column)
    return kept, skipped


def _number(value: Any) -> float | None:
    value = float(value)
    return None if np.isnan(value) else round(value, 6)


def mine(
    frame: pd.DataFrame,
    y: pd.Series,
    columns: list[str],
    *,
    method: str = "tree",
    max_bins: int = 5,
    min_hit_rate: float = 0.01,
    min_lift: float = 2.0,
    labels: dict[str, tuple[str | None, str | None]] | None = None,
    fields: dict[str, str] | None = None,
    special: dict[str, list[float]] | None = None,
    existing: Evaluation | None = None,
    terminal: set[str] | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Candidates sorted by lift, each with its rule and, given `existing`, its effect on the version.

    `columns` are searched by name; `fields` maps each to the field its rules read (see
    `rule_fields`), `labels` to its display names and `special` to its special codes, which
    are kept out of the fit and the hits. `existing` is the version evaluated on the
    same rows. Rows it rejects or reviews are already covered, and rows a terminal rule passed
    (a whitelist) cannot be changed by a new rule, so a candidate's ``new_hits`` are its hits
    among the rows the version passes today. Only the first `limit` candidates are measured
    and returned; ``total`` counts them all.
    """
    labels, fields = labels or {}, fields or {}
    special = {c: sorted({float(v) for v in codes}) for c, codes in (special or {}).items() if codes}
    kept, dropped = searchable(frame, y, columns, special)
    skipped = [{"column": c, "field": fields.get(c, c), "reason": reason} for c, reason in dropped]
    if not kept:
        raise MiningError("no_numeric_columns", "No numeric column that kivi can search", skipped=skipped)
    # kivi refuses codes of a column it does not search.
    special = {c: special[c] for c in kept if c in special}
    numbers = frame[kept].apply(pd.to_numeric, errors="coerce")
    try:
        table = rule_candidates(
            numbers,
            y,
            method=method,
            max_bins=max_bins,
            min_hit_rate=min_hit_rate,
            min_lift=min_lift,
            special=special or None,
        )
    except ValueError as exc:
        raise MiningError("mining_failed", str(exc)) from exc
    total = len(table)
    if limit is not None:
        table = table.iloc[:limit]

    hits = (
        apply_rules(numbers, table, special=special or None)
        if len(table)
        else pd.DataFrame(index=frame.index)
    )
    baseline = None
    blocked = locked = None
    if existing is not None:
        blocked = (existing.decision != "pass").to_numpy()
        locked = (existing.decision == "pass").to_numpy() & existing.deciding_rule.isin(
            terminal or set()
        ).to_numpy()
        base = rule_set_table(pd.DataFrame({EXISTING: blocked}, index=frame.index), y).iloc[0]
        baseline = {
            "approval_rate": _number(base["approval_rate"]),
            "approved_bad_rate": _number(base["approved_event_rate"]),
        }

    candidates = []
    for key, row in table.iterrows():
        column, operator, threshold = row["variable"], row["operator"], float(row["threshold"])
        field = fields.get(column, column)
        label, label_en = labels.get(column, (None, None))
        codes = special.get(column, [])
        hit = hits[key].to_numpy()
        item: dict[str, Any] = {
            "key": str(key),
            "column": column,
            "field": field,
            "label": label,
            "label_en": label_en,
            "operator": operator,
            "op": OPS[operator],
            "threshold": threshold,
            "hits": int(row["hits"]),
            "hit_rate": _number(row["hit_rate"]),
            "known": int(row["known"]),
            "bad": int(row["event"]),
            "bad_rate": _number(row["event_rate"]),
            "lift": _number(row["lift"]),
            "new_hits": None,
            "new_bad": None,
            "new_bad_rate": None,
            "approval_rate_after": None,
            "approved_bad_rate_after": None,
            "overlaps": [],
            "special": risky_codes(operator, threshold, codes),
            "rule": candidate_rule(field, operator, threshold, label, label_en, codes),
        }
        if existing is not None:
            effective = hit & ~locked
            waterfall = rule_set_table(
                pd.DataFrame({EXISTING: blocked, "candidate": effective}, index=frame.index), y
            ).loc["candidate"]
            new_mask = effective & ~blocked
            new_known = int(y[new_mask].notna().sum())
            item |= {
                "new_hits": int(waterfall["new_hits"]),
                "new_bad": int(waterfall["new_event"]),
                "new_bad_rate": round(int(waterfall["new_event"]) / new_known, 6) if new_known else None,
                "approval_rate_after": _number(waterfall["approval_rate"]),
                "approved_bad_rate_after": _number(waterfall["approved_event_rate"]),
            }
            shared = existing.hits.loc[hit].sum() if len(existing.hits.columns) else pd.Series(dtype=int)
            item["overlaps"] = [
                {"code": str(code), "hits": int(n)}
                for code, n in shared.sort_values(ascending=False, kind="stable").items()
                if n > 0
            ][:3]
        candidates.append(item)

    known = y.notna()
    return {
        "columns": kept,
        "special": special,
        "skipped": skipped,
        "rows": int(len(frame)),
        "known": int(known.sum()),
        "bad_rate": _number(y[known].mean()) if known.any() else None,
        "baseline": baseline,
        "candidates": candidates,
        "total": total,
    }
