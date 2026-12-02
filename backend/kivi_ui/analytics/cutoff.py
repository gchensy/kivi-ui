"""Cut-off analysis: what a decline threshold on a model's score approves, declines and costs.

kivi's ``cutoff_table`` approves a risk score at or below each cut-off. kivi-ui scores rise as
risk falls, so the table runs on the negated score with the explicit cut-offs ``-X``: cut-off
``X`` approves scores of at least ``X`` and declines those below it, exactly the rows that the
rule ``model:CODE.score lt X`` hits. Scores are whole points, so every cut-off is a whole number.
"""

import math
import warnings
from collections.abc import Iterable
from typing import Any

import numpy as np
import pandas as pd
from kivi.binning import bin_edges
from kivi.strategy import cutoff_table

from ..rules.dsl import Definition, conditions


def _f(value: Any, digits: int = 6) -> float | None:
    return None if value is None or not np.isfinite(value) else round(float(value), digits)


def quantile_thresholds(score: pd.Series, count: int) -> list[int]:
    """kivi's quantile cut-offs (``cutoffs=count``) as whole-point thresholds on the score scale.

    A kivi cut-off ``c`` on the negated score approves ``-score <= c``, that is ``score >= -c``,
    which on whole points is ``score >= ceil(-c)``. Its last cut-off approves everything.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # tied scores leave fewer cut-offs, as in kivi
        edges = bin_edges(-score.to_numpy(dtype=float), bins=count)
    lowest = int(score.min())
    return sorted({math.ceil(-e - 1e-9) if np.isfinite(e) else lowest for e in edges[1:]})


def table(
    score: pd.Series,
    target: pd.Series,
    thresholds: Iterable[int],
    *,
    revenue: pd.Series | None = None,
    loss: pd.Series | None = None,
) -> list[dict[str, Any]]:
    """One row per threshold, lowest first: the approved book and what the decline rule avoids."""
    values = sorted({int(t) for t in thresholds})
    result = cutoff_table(
        -score.astype(float),
        target.astype(int),
        cutoffs=[-float(t) for t in reversed(values)],
        revenue=revenue,
        loss=loss,
    )
    total = len(score)
    rows = []
    for cutoff, r in result.iterrows():
        approved = int(r["approved"])
        row: dict[str, Any] = {
            "threshold": int(round(-cutoff)),
            "approved": approved,
            "approval_rate": _f(r["approval_rate"]),
            "approved_bad": int(r["approved_event"]),
            "approved_bad_rate": _f(r["approved_event_rate"]),
            "declined": total - approved,
            "declined_bad_share": _f(r["rejected_event_share"]),
            "declined_good_share": _f(r["rejected_non_event_share"]),
        }
        for column in ("approved_revenue", "approved_loss", "profit"):
            if column in result.columns:
                row[column] = _f(r[column], 2)
        rows.append(row)
    return sorted(rows, key=lambda r: r["threshold"])


def decline_threshold(op: str, value: float) -> int:
    """The whole-point ``X`` of ``score lt X`` that declines the same scores as ``score op value``."""
    return math.ceil(value) if op == "lt" else math.floor(value) + 1


def current_rules(definition: Definition, code: str) -> list[dict[str, Any]]:
    """Enabled decline rules of a version that test ``model:CODE.score`` with ``lt`` or ``le``.

    ``simple`` says the condition is the rule's only one, so the rule declines exactly the rows
    below the threshold; otherwise the rule's other conditions change which rows it declines.
    """
    field = f"model:{code}.score"
    found = []
    for rule in definition.rules:
        if not rule.enabled or rule.decision != "reject":
            continue
        every = list(conditions(rule.when))
        for c in every:
            if c.field == field and c.op in ("lt", "le") and isinstance(c.value, int | float):
                found.append(
                    {
                        "rule": rule.code,
                        "name": rule.name,
                        "name_en": rule.name_en,
                        "op": c.op,
                        "value": c.value,
                        "threshold": decline_threshold(c.op, float(c.value)),
                        "simple": len(every) == 1,
                    }
                )
    return found
