"""Score reason codes: the variables that cost an applicant the most points."""

import numpy as np
import pandas as pd

from kivi_ui.analytics.reasons import reason_codes, reason_columns


def scorecard() -> dict:
    """Three variables in the model's order: income (numeric), city (category), age (numeric)."""
    income = {"kind": "numeric", "cuts": [5000.0, 9000.0], "special": [], "levels": {}}
    city = {"kind": "category", "cuts": [], "special": [], "levels": {"east": "c:east", "north": "c:north"}}
    age = {"kind": "numeric", "cuts": [30.0], "special": [], "levels": {}}
    # Base points 90 over three variables: a value in no bin earns the neutral 30.
    return {
        "intercept": 0.0,
        "scale": {"factor": 1.0, "offset": 90.0},
        "features": [
            {
                "code": "income",
                "name": "月收入",
                "name_en": "Income",
                "column": "income",
                "rule": income,
                "bins": [
                    {"code": "b0", "points": 20},
                    {"code": "b1", "points": 45},
                    {"code": "b2", "points": 60},
                    {"code": "missing", "points": 30},
                ],
            },
            {
                "code": "city",
                "name": "城市",
                "name_en": None,
                "column": "city",
                "rule": city,
                "bins": [{"code": "c:east", "points": 10}, {"code": "c:north", "points": 50}],
            },
            {
                "code": "age",
                "name": "年龄",
                "name_en": "Age",
                "column": "c8",
                "rule": age,
                "bins": [{"code": "b0", "points": 15}, {"code": "b1", "points": 55}],
            },
        ],
    }


def test_reasons_are_the_costliest_variables_first():
    frame = pd.DataFrame(
        {
            "income": [3000, 12000, np.nan, 7000, 6000],
            "city": ["east", "north", "west", "east", None],
            "c8": [25, 40, 25, 45, 50],
        }
    )
    got = reason_codes(scorecard(), frame)
    # Row 0: income costs 60-20=40, city 50-10=40, age 55-15=40: a three-way tie keeps model order.
    assert [(r["code"], r["cost"]) for r in got[0]] == [("income", 40), ("city", 40), ("age", 40)]
    assert got[0][0] == {
        "code": "income",
        "name": "月收入",
        "name_en": "Income",
        "unit": None,
        "group": {"kind": "interval", "lower": None, "upper": 5000.0},
        "unseen": False,
        "points": 20,
        "best": 60,
        "worst": 20,
        "cost": 40,
    }
    # Row 1 is in every variable's best bin: no reasons.
    assert got[1] == []
    # Row 2: missing income has its own bin (60-30=30); "west" is in no bin of city, so it earns
    # the neutral 30 and costs 50-30=20, flagged as unseen.
    assert [(r["code"], r["cost"], r["group"]["kind"], r["unseen"]) for r in got[2]] == [
        ("age", 40, "interval", False),
        ("income", 30, "missing", False),
        ("city", 20, "other", True),
    ]
    # Row 3: city costs 40, and income in the middle bin 60-45=15.
    assert [(r["code"], r["cost"]) for r in got[3]] == [("city", 40), ("income", 15)]
    # Row 4: city has no missing bin, so a missing city earns the neutral 30 and costs 20.
    assert [(r["code"], r["cost"], r["group"]["kind"], r["unseen"]) for r in got[4]] == [
        ("city", 20, "missing", True),
        ("income", 15, "interval", False),
    ]
    # The bar's range: city's bins score 10 and 50, and the neutral 30 lies inside.
    assert (got[4][0]["best"], got[4][0]["worst"], got[4][0]["points"]) == (50, 10, 30)


def test_top_limits_the_reasons_and_columns_match_the_lists():
    frame = pd.DataFrame(
        {"income": [3000, 6000, 12000], "city": ["east", "east", "north"], "c8": [25, 25, 40]}
    )
    assert [len(r) for r in reason_codes(scorecard(), frame, top=2)] == [2, 2, 0]
    columns = reason_columns(scorecard(), frame)
    assert list(columns.columns) == ["reason_1", "reason_2", "reason_3"]
    lists = reason_codes(scorecard(), frame)
    for i in range(len(frame)):
        codes = [c for c in columns.iloc[i].tolist() if isinstance(c, str)]
        assert codes == [r["code"] for r in lists[i]]
    assert columns.iloc[2].isna().all()  # no variable costs this row anything
    # More reasons asked for than the model has variables.
    wide = reason_columns(scorecard(), frame, top=5)
    assert list(wide.columns) == [f"reason_{k}" for k in range(1, 6)]
    assert wide.iloc[0, :3].tolist() == ["income", "city", "age"] and wide.iloc[0, 3:].isna().all()


def test_a_missing_value_that_joined_a_bin_is_reported_as_missing():
    card = scorecard()
    card["features"][0]["rule"] = card["features"][0]["rule"] | {"missing_as": 3000.0}
    frame = pd.DataFrame({"income": [np.nan, 3000], "city": ["north", "north"], "c8": [40, 40]})
    got = reason_codes(card, frame)
    # Both rows score income in the lowest bin, but the first applicant gave no income.
    assert [(r["code"], r["cost"], r["points"]) for r in got[0]] == [("income", 40, 20)]
    assert got[0][0]["group"] == {"kind": "missing"} and got[0][0]["unseen"] is False
    assert got[1][0]["group"] == {"kind": "interval", "lower": None, "upper": 5000.0}
