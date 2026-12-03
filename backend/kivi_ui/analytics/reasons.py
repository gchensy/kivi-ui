"""Score reason codes: the variables that cost an applicant the most points.

A variable costs an applicant the points of its best bin minus the points the applicant got, the
definition of ``kivi.scorecard.reason_codes``; the costliest come first, and a variable that costs
nothing is never a reason. kivi-ui keeps a scorecard as the bins and points of each variable, so
the costs are read from those rather than from a kivi points table.

A value in no bin of the model (missing where the training sample had no missing values, or a
category it never saw) is scored with a WOE of 0, so it earns the neutral share of the base points.
kivi leaves such ``unseen`` values out of the reasons, but here they can cost many points, and an
adverse-action notice that left them out would hide what lowered the score: they are reasons, with
``unseen`` set.
"""

from typing import Any

import numpy as np
import pandas as pd

from . import binning

TOP = 3


def neutral_points(result: dict[str, Any]) -> float:
    """The points of a WOE of 0: each variable's share of the base points, as training gives bins."""
    scale = result["scale"]
    base = float(scale["offset"]) - float(scale["factor"]) * float(result["intercept"])
    return base / max(len(result["features"]), 1)


def _points(f: dict[str, Any]) -> dict[str, float]:
    return {b["code"]: b["points"] for b in f["bins"] if b.get("points") is not None}


def costs(result: dict[str, Any], frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """The bin code, the points and the cost of every row, one column per model variable.

    `frame` holds the model inputs by their column names, as `training.score_frame` takes them.
    """
    neutral = int(round(neutral_points(result)))
    groups, points, cost = {}, {}, {}
    for f in result["features"]:
        rule = binning.Rule.from_dict(f["rule"])
        by_bin = _points(f)
        best = max(by_bin.values()) if by_bin else neutral
        codes = rule.assign(frame[f["column"]])
        got = codes.map(by_bin).fillna(neutral).astype(float)
        groups[f["code"]], points[f["code"]] = codes, got
        cost[f["code"]] = (best - got).clip(lower=0)
    return tuple(pd.DataFrame(part, index=frame.index) for part in (groups, points, cost))


def _ranked(cost: pd.DataFrame, top: int) -> np.ndarray:
    """Column positions of each row's costliest variables, -1 where fewer variables cost points.

    Equal costs keep the model's order of variables (by information value).
    """
    values = cost.to_numpy()
    order = np.argsort(-values, axis=1, kind="stable")[:, :top]
    kept = np.take_along_axis(values, order, axis=1) > 0
    return np.where(kept, order, -1)


def reason_codes(result: dict[str, Any], frame: pd.DataFrame, top: int = TOP) -> list[list[dict[str, Any]]]:
    """Each row's reasons, costliest first: the variable, its bin, its points and what it cost.

    ``best`` and ``worst`` are the variable's highest and lowest bin points, to place the
    applicant's points in its range.
    """
    features = result["features"]
    rules = [binning.Rule.from_dict(f["rule"]) for f in features]
    neutral = int(round(neutral_points(result)))
    ranges = []
    for f in features:
        values = list(_points(f).values()) or [neutral]
        ranges.append((int(max(values)), int(min(values + [neutral]))))
    groups, points, cost = costs(result, frame)
    ranked = _ranked(cost, top)
    # A missing value that joined another value's bin (missing_as) is still reported as missing.
    missing = np.column_stack([frame[f["column"]].isna().to_numpy() for f in features])
    rows = []
    for i in range(len(frame)):
        reasons = []
        for j in ranked[i]:
            if j < 0:
                break
            f, code = features[j], groups.iloc[i, j]
            unseen = code not in _points(f)
            reasons.append(
                {
                    "code": f["code"],
                    "name": f["name"],
                    "name_en": f.get("name_en"),
                    "unit": f.get("unit"),
                    "group": {"kind": "missing"} if missing[i, j] else rules[j].describe(code),
                    "unseen": unseen,
                    "points": int(points.iloc[i, j]),
                    "best": ranges[j][0],
                    "worst": ranges[j][1],
                    "cost": int(round(cost.iloc[i, j])),
                }
            )
        rows.append(reasons)
    return rows


def reason_columns(result: dict[str, Any], frame: pd.DataFrame, top: int = TOP) -> pd.DataFrame:
    """Columns ``reason_1`` to ``reason_<top>`` with each row's costliest variable codes, or None."""
    codes = np.array([f["code"] for f in result["features"]] + [None], dtype=object)
    _, _, cost = costs(result, frame)
    ranked = _ranked(cost, top)
    # -1 picks the trailing None.
    return pd.DataFrame(
        {f"reason_{k + 1}": codes[ranked[:, k]] if k < ranked.shape[1] else None for k in range(top)},
        index=frame.index,
    )
