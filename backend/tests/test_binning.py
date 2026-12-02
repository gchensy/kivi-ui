import json

import numpy as np
import pandas as pd
import pytest
from kivi.binning import bin_edges
from kivi.datasets import load_bank
from kivi.woe import woe_table
from pydantic import ValidationError

from kivi_ui.analytics.binning import (
    NUMERIC_METHODS,
    BinningError,
    BinSpec,
    Rule,
    fit,
    iv_level,
    observed_levels,
    psi,
    psi_table_value,
    report,
)

ROWS = 3000


@pytest.fixture(scope="module")
def sample() -> tuple[pd.Series, pd.Series]:
    """A numeric feature whose bad rate rises with its value, with 5% missing."""
    rng = np.random.default_rng(11)
    risk = rng.normal(size=ROWS)
    target = pd.Series((rng.random(ROWS) < 1 / (1 + np.exp(1.5 - 1.2 * risk))).astype(int))
    values = pd.Series(np.round(50 + 10 * risk + rng.normal(0, 4, ROWS), 1))
    values[rng.random(ROWS) < 0.05] = np.nan
    return values, target


@pytest.fixture(scope="module")
def levels() -> tuple[pd.Series, pd.Series]:
    rng = np.random.default_rng(5)
    values = pd.Series(rng.choice(list("abcde"), ROWS, p=[0.5, 0.3, 0.16, 0.03, 0.01]), dtype=object)
    target = pd.Series((rng.random(ROWS) < np.where(values == "a", 0.1, 0.3)).astype(int))
    values[rng.random(ROWS) < 0.04] = None
    return values, target


def intervals(result: dict) -> list[dict]:
    return [b for b in result["bins"] if b["kind"] == "interval"]


@pytest.mark.parametrize("method", NUMERIC_METHODS)
def test_every_numeric_method_bins_all_rows(sample, method):
    values, target = sample
    spec = BinSpec(method=method, bins=5, cuts=[40, 50, 60] if method == "manual" else [])
    rule, _ = fit(values, target, spec, "numeric")
    result = report(rule, values, target)

    assert rule.kind == "numeric" and rule.cuts == sorted(rule.cuts)
    assert 2 <= len(intervals(result)) <= 5
    assert sum(b["count"] for b in result["bins"]) == result["rows"] == ROWS
    assert sum(b["share"] for b in result["bins"]) == pytest.approx(1, abs=1e-5)
    assert all(b["bad"] + b["good"] == b["count"] for b in result["bins"])
    assert [b["count"] for b in result["bins"] if b["kind"] == "missing"] == [values.isna().sum()]
    assert result["missing_rate"] == pytest.approx(values.isna().mean(), abs=1e-6)
    # Intervals are contiguous and open-ended.
    bounds = [(b["lower"], b["upper"]) for b in intervals(result)]
    assert bounds[0][0] is None and bounds[-1][1] is None
    assert all(left[1] == right[0] for left, right in zip(bounds, bounds[1:], strict=False))
    assert result["iv"] > 0.1 and result["level"] == iv_level(result["iv"])
    json.dumps(result, allow_nan=False)


def test_monotonic_trend_follows_the_data(sample):
    values, target = sample
    rule, _ = fit(values, target, BinSpec(method="monotonic", bins=6), "numeric")
    rising = report(rule, values, target)
    assert rising["trend"] == "increasing"
    rates = [b["bad_rate"] for b in intervals(rising)]
    assert rates == sorted(rates)

    flipped = -values
    rule, _ = fit(flipped, target, BinSpec(method="monotonic", bins=6), "numeric")
    falling = report(rule, flipped, target)
    assert falling["trend"] == "decreasing"
    assert len(intervals(falling)) >= 2


def test_information_value_matches_kivi(sample):
    values, target = sample
    rule, _ = fit(values, target, BinSpec(method="quantile", bins=5), "numeric")
    result = report(rule, values, target)
    assert result["iv"] == pytest.approx(sum(b["iv"] for b in result["bins"]), abs=1e-9)

    groups = pd.cut(values, bin_edges(values.dropna(), 5), labels=False).fillna(-1)
    expected = woe_table(groups, target).loc[[0, 1, 2, 3, 4, -1]]  # intervals, then missing
    assert result["iv"] == pytest.approx(expected.iv.sum(), abs=1e-4)
    assert [b["count"] for b in result["bins"]] == list(expected.event + expected.non_event)
    assert [b["woe"] for b in result["bins"]] == pytest.approx(list(expected.woe), abs=1e-5)


def test_special_values_and_missing_get_their_own_bins(sample):
    values, target = sample
    coded = values.copy()
    coded[::20] = -1
    coded[7::50] = -99
    spec = BinSpec(method="quantile", bins=4, special=[-1, -99, -1])
    assert spec.special == [-99, -1]
    rule, _ = fit(coded, target, spec, "numeric")
    result = report(rule, coded, target)

    special = [b for b in result["bins"] if b["kind"] == "special"]
    assert [(b["code"], b["value"]) for b in special] == [("s0", -99), ("s1", -1)]
    assert [b["count"] for b in special] == [(coded == -99).sum(), (coded == -1).sum()]
    assert result["bins"][:2] == special  # special bins come first, missing last
    assert result["bins"][-1]["kind"] == "missing"
    assert result["bins"][-1]["count"] == coded.isna().sum()
    # Codes are left out of the fit: every cut lies inside the observed range.
    observed = coded[~coded.isin([-1, -99])].dropna()
    assert observed.min() < min(rule.cuts) and len(intervals(result)) == 4
    assert sum(b["count"] for b in result["bins"]) == ROWS


def test_manual_cuts_give_exactly_one_more_interval(sample):
    values, target = sample
    spec = BinSpec(method="manual", cuts=[60, 40, 50, 50, float("inf")])
    assert spec.cuts == [40, 50, 60]
    rule, notes = fit(values, target, spec, "numeric")
    assert rule.cuts == [40, 50, 60] and notes == []
    bounds = [(b["lower"], b["upper"]) for b in intervals(report(rule, values, target))]
    assert bounds == [(None, 40), (40, 50), (50, 60), (60, None)]
    assert rule.assign(pd.Series([40, 40.1, 1e9, None])).tolist() == ["b0", "b1", "b3", "missing"]
    with pytest.raises(ValidationError):
        BinSpec(method="manual", cuts=[])


def test_category_binning_merges_rare_levels(levels):
    values, target = levels
    rule, _ = fit(values, target, BinSpec(method="category", min_bin_share=0.05), "category")
    assert rule.kind == "category"
    assert rule.levels == {"a": "c:a", "b": "c:b", "c": "c:c", "d": "other", "e": "other"}

    result = report(rule, values, target)
    assert [b["code"] for b in result["bins"]] == ["c:a", "c:b", "c:c", "other", "missing"]
    assert [b.get("value") for b in result["bins"][:3]] == ["a", "b", "c"]
    other = next(b for b in result["bins"] if b["code"] == "other")
    assert other["count"] == values.isin(["d", "e"]).sum()
    assert result["trend"] == "unordered" and result["rows"] == ROWS

    unseen = rule.assign(pd.Series(["a", "zzz", None, "e"], dtype=object))
    assert unseen.tolist() == ["c:a", "other", "missing", "other"]


def test_category_binning_keeps_two_levels_and_limits_cardinality(levels):
    values, target = levels
    rule, _ = fit(values, target, BinSpec(method="category", min_bin_share=0.5), "category")
    assert sorted(code for code in rule.levels.values() if code != "other") == ["c:a", "c:b"]

    many = pd.Series([f"v{i % 61}" for i in range(ROWS)])
    with pytest.raises(BinningError) as error:
        fit(many, target, BinSpec(method="category"), "category")
    assert error.value.code == "too_many_categories" and error.value.detail["limit"] == 60


def test_rule_round_trips_through_json(sample, levels):
    values, target = sample
    coded = values.where(values.index % 25 != 0, -1)
    numeric, _ = fit(coded, target, BinSpec(method="tree", special=[-1]), "numeric")
    category, _ = fit(*levels, BinSpec(method="category"), "category")
    for rule, data in ((numeric, coded), (category, levels[0])):
        again = Rule.from_dict(json.loads(json.dumps(rule.to_dict())))
        assert again == rule
        pd.testing.assert_series_equal(again.assign(data), rule.assign(data))


def test_psi_of_a_sample_against_itself_is_zero(sample, levels):
    values, target = sample
    rule, _ = fit(values, target, BinSpec(method="quantile"), "numeric")
    assert psi(rule, values, values) == pytest.approx(0, abs=1e-12)
    assert psi(rule, values, values.sample(frac=1, random_state=1)) == pytest.approx(0, abs=1e-12)
    assert psi(rule, values, values + 8) > 0.25

    category, _ = fit(*levels, BinSpec(method="category"), "category")
    groups = category.assign(levels[0])
    assert psi_table_value(groups, groups) == pytest.approx(0, abs=1e-12)
    assert psi_table_value(groups[:1000], groups[1000:]) < 0.05


def test_order_and_describe():
    rule = Rule("numeric", cuts=[1.5, 3.0], special=[-1.0])
    codes = ["missing", "b1", "s0", "b10", "b0", "other", "b2"]
    assert rule.order(codes) == ["s0", "b0", "b1", "b2", "b10", "other", "missing"]
    assert rule.describe("b0") == {"kind": "interval", "lower": None, "upper": 1.5}
    assert rule.describe("b2") == {"kind": "interval", "lower": 3.0, "upper": None}
    assert rule.describe("s0") == {"kind": "special", "value": -1.0}
    assert rule.describe("c:x") == {"kind": "category", "value": "x"}
    assert [iv_level(v) for v in (0.01, 0.05, 0.2, 0.4, 0.6)] == [
        "useless",
        "weak",
        "medium",
        "strong",
        "suspicious",
    ]


def test_unusable_inputs_raise_binning_errors(sample):
    values, target = sample
    with pytest.raises(BinningError) as error:
        fit(pd.Series([np.nan] * 10), target[:10], BinSpec(), "numeric")
    assert error.value.code == "no_observations"
    with pytest.raises(BinningError) as error:
        fit(pd.Series([-1.0] * 10), target[:10], BinSpec(special=[-1]), "numeric")
    assert error.value.code == "no_observations"
    with pytest.raises(BinningError) as error:
        fit(values, pd.Series(0, index=values.index), BinSpec(method="chimerge"), "numeric")
    assert error.value.code == "binning_failed"


# ---- Ordinal categories ------------------------------------------------------------------------

EDUCATION = ["primary", "secondary", "tertiary"]


@pytest.fixture(scope="module")
def bank() -> tuple[pd.Series, pd.Series]:
    frame = load_bank()
    return frame.education, frame.target


@pytest.fixture(scope="module")
def grades() -> tuple[pd.Series, pd.Series]:
    """Six ordered grades whose bad rate falls from g1 to g6, not evenly, with 2% missing."""
    rng = np.random.default_rng(23)
    order = [f"g{i}" for i in range(1, 7)]
    values = pd.Series(rng.choice(order, ROWS, p=[0.1, 0.15, 0.25, 0.25, 0.15, 0.1]), dtype=object)
    rate = values.map(dict(zip(order, [0.4, 0.33, 0.2, 0.18, 0.1, 0.05], strict=True)))
    target = pd.Series((rng.random(ROWS) < rate).astype(int))
    values[rng.random(ROWS) < 0.02] = None
    return values, target


def ordinal(order, **fields) -> BinSpec:
    return BinSpec(method="ordinal", order=order, **fields)


def test_ordinal_groups_adjacent_levels_and_keeps_left_out_levels_apart(bank):
    values, target = bank
    rule, notes = fit(values, target, ordinal(EDUCATION, bins=2), "category")
    assert notes == []
    assert rule.kind == "category" and rule.groups == ["c:primary, secondary", "c:tertiary"]
    assert rule.levels == {
        "unknown": "c:unknown",
        "primary": "c:primary, secondary",
        "secondary": "c:primary, secondary",
        "tertiary": "c:tertiary",
    }
    assert rule.describe("c:unknown") == {"kind": "special", "value": "unknown"}
    assert rule.describe("c:tertiary") == {"kind": "category", "value": "tertiary"}

    result = report(rule, values, target)
    assert [b["code"] for b in result["bins"]] == ["c:primary, secondary", "c:tertiary", "c:unknown"]
    assert result["trend"] == "increasing"  # tertiary has the highest event rate
    assert sum(b["count"] for b in result["bins"]) == len(values)
    unknown = result["bins"][-1]
    assert (unknown["kind"], unknown["count"]) == ("special", (values == "unknown").sum())


@pytest.mark.parametrize("bins", [2, 3, 4])
@pytest.mark.parametrize("direction", ["auto", "decreasing"])
def test_ordinal_joins_only_neighbours_and_follows_the_direction(grades, bins, direction):
    values, target = grades
    order = [f"g{i}" for i in range(1, 7)]
    spec = ordinal(order, bins=bins, direction=direction, min_bin_share=0.05)
    rule, _ = fit(values, target, spec, "category")
    assert 2 <= len(rule.groups) <= bins
    # Each group is a run of adjacent levels, and the groups follow the order.
    position = [rule.groups.index(rule.levels[level]) for level in order]
    assert position == sorted(position) and set(position) == set(range(len(rule.groups)))

    result = report(rule, values, target)
    assert [b["code"] for b in result["bins"]] == [*rule.groups, "missing"]
    woe = [b["woe"] for b in result["bins"][:-1]]
    assert (np.diff(woe) < 0).all() and result["trend"] == "decreasing"


def test_ordinal_direction_against_the_data_leaves_one_group(grades):
    values, target = grades
    rule, _ = fit(values, target, ordinal([f"g{i}" for i in range(1, 7)], direction="increasing"), "category")
    assert len(rule.groups) == 1 and report(rule, values, target)["trend"] == "flat"


def test_ordinal_levels_outside_the_data(bank):
    values, target = bank
    order = ["none", *EDUCATION, "doctorate"]
    rule, _ = fit(values, target, ordinal(order, bins=4), "category")
    # Levels the data lack join a neighbouring group; values outside the order and the data are "other".
    assert rule.levels["none"] == rule.levels["primary"]
    assert rule.levels["doctorate"] == rule.levels["tertiary"]
    groups = rule.assign(pd.Series(["doctorate", "phd", None, "unknown"], dtype=object))
    assert groups.tolist() == [rule.levels["tertiary"], "other", "missing", "c:unknown"]


def test_ordinal_rule_round_trips_and_old_rules_still_load(bank):
    values, target = bank
    rule, _ = fit(values, target, ordinal(EDUCATION, bins=2), "category")
    again = Rule.from_dict(json.loads(json.dumps(rule.to_dict())))
    assert again == rule and again.groups == rule.groups
    pd.testing.assert_series_equal(again.assign(values), rule.assign(values))

    saved = {"kind": "category", "cuts": [], "special": [], "levels": {"a": "c:a", "b": "other"}}
    old = Rule.from_dict(saved)
    assert old.groups == [] and old.to_dict() == saved
    assert old.describe("c:a") == {"kind": "category", "value": "a"}
    assert old.order(["missing", "other", "c:b", "c:a"]) == ["c:a", "c:b", "other", "missing"]


def test_ordinal_specs_are_validated(bank, sample):
    for order in ([], ["primary"], ["primary", "secondary", "primary"]):
        with pytest.raises(ValidationError):
            ordinal(order)
    assert BinSpec(method="category", order=[]).order == []

    values, target = bank
    with pytest.raises(BinningError) as error:
        fit(values, target, ordinal(["primary", "none"]), "category")
    assert error.value.code == "ordinal_levels"
    with pytest.raises(BinningError) as error:
        fit(sample[0], sample[1], ordinal(["1", "2"]), "numeric")
    assert error.value.code == "method_mismatch"
    many = pd.Series([f"v{i % 61}" for i in range(ROWS)])
    with pytest.raises(BinningError) as error:
        fit(many, target[:ROWS], ordinal(["v1", "v2"]), "category")
    assert error.value.code == "too_many_categories"


def test_observed_levels_count_each_value(bank):
    values, _ = bank
    assert observed_levels(values) == [
        {"value": "secondary", "count": 2306},
        {"value": "tertiary", "count": 1350},
        {"value": "primary", "count": 678},
        {"value": "unknown", "count": 187},
    ]
    assert observed_levels(pd.Series([f"v{i}" for i in range(61)])) == []
