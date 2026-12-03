"""Master-scale grades: one rating scale that every model's probability of default maps onto.

The scale is kivi's ``master_scale`` over a geometric grid of grade PDs, from 0.3% for grade A to
30% for grade H, so each grade's PD is about 1.9 times the one before. ``assign_grades`` gives a
probability the grade whose interval holds it (a PD on a bound goes to the better grade). The
grade table checks the model's mean PD in each grade against the bad rate observed in it with
kivi's Jeffreys test, the test of the EBA guidelines: a small p-value means the model
underestimates the grade's risk. The test takes the model's own PDs, not the grade's nominal PD:
grade H holds every PD from about 22% up, so its nominal 30% says little about the model there.
"""

from typing import Any

import numpy as np
import pandas as pd
from kivi.calibration import assign_grades, hosmer_lemeshow, jeffreys_test, master_scale

GRADES = list("ABCDEFGH")
SCALE = master_scale(np.geomspace(0.003, 0.3, len(GRADES)), labels=GRADES)
SIGNIFICANCE = 0.05
# Hosmer-Lemeshow groups expect at least this many bads and goods; sparser grades join a neighbour.
MIN_EXPECTED = 5


def grades(probability: pd.Series | np.ndarray) -> pd.Series:
    """The grade of each probability, as text ("A" to "H")."""
    values = np.asarray(probability, dtype=float)
    index = probability.index if isinstance(probability, pd.Series) else None
    return pd.Series(np.asarray(assign_grades(values, SCALE), dtype=object), index=index, name="grade")


def scale() -> list[dict[str, Any]]:
    """The master scale: each grade's PD and the interval of probabilities it takes."""
    return [
        {"grade": g, "lower": float(row.lower), "pd": float(row.probability), "upper": float(row.upper)}
        for g, row in SCALE.iterrows()
    ]


def _r(value: float | None, digits: int = 6) -> float | None:
    return None if value is None or not np.isfinite(value) else round(float(value), digits)


def grade_table(probability: pd.Series, target: pd.Series) -> list[dict[str, Any]]:
    """Rows, bad rate and mean model PD of each grade, and the Jeffreys test of that mean PD.

    Every grade of the scale is listed, empty ones with zero rows and no test.
    """
    p, y = np.asarray(probability, dtype=float), np.asarray(target)
    frame = pd.DataFrame({"grade": grades(p).to_numpy(), "p": p, "y": y})
    total = len(frame)
    rows = []
    for item in scale():
        part = frame[frame.grade == item["grade"]]
        n, bad = len(part), int(part.y.sum())
        p_value = float(jeffreys_test(bad, n, float(part.p.mean()))) if n else None
        rows.append(
            item
            | {
                "count": n,
                "share": _r(n / total) if total else None,
                "bad": bad,
                "bad_rate": _r(bad / n) if n else None,
                "mean_probability": _r(part.p.mean()) if n else None,
                # Four significant digits: decimals would turn a tiny p-value into 0.
                "p_value": float(f"{p_value:.4g}") if p_value is not None else None,
                "underestimated": p_value is not None and p_value < SIGNIFICANCE,
            }
        )
    return rows


def hosmer_lemeshow_test(table: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The Hosmer-Lemeshow test of a grade table's grades together, or None with under two groups.

    Neighbouring grades are pooled until each group expects ``MIN_EXPECTED`` bads and goods: the
    chi-square approximation fails on sparse groups, where one bad in a near-empty grade A would
    dominate the statistic. The PDs were not fitted on the tested rows (a monitoring window, an
    out-of-time sample), so no degrees of freedom are taken off (``ddof=0``, as kivi advises).
    """
    groups: list[list[float]] = []  # [bad, count, expected bads]
    open_group = [0.0, 0.0, 0.0]
    for row in table:
        if not row["count"] or row["mean_probability"] is None:
            continue
        open_group = [
            open_group[0] + row["bad"],
            open_group[1] + row["count"],
            open_group[2] + row["count"] * row["mean_probability"],
        ]
        if open_group[2] >= MIN_EXPECTED and open_group[1] - open_group[2] >= MIN_EXPECTED:
            groups.append(open_group)
            open_group = [0.0, 0.0, 0.0]
    if open_group[1]:
        if groups:
            groups[-1] = [a + b for a, b in zip(groups[-1], open_group, strict=True)]
        else:
            groups.append(open_group)
    if len(groups) < 2:
        return None
    bad, count, expected = (np.array(column) for column in zip(*groups, strict=True))
    statistic, p_value = hosmer_lemeshow(bad.astype(int), count.astype(int), expected / count, ddof=0)
    return {"statistic": _r(statistic, 4), "p_value": float(f"{p_value:.4g}"), "groups": len(groups)}
