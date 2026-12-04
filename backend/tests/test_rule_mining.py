"""Rule mining: kivi.rules candidates on a labelled dataset, converted into the rule language."""

import numpy as np
import pandas as pd
import pytest
from conftest import loan_frame, upload
from kivi.rules import rule_candidates
from test_strategies import API, MISSING, Sessions, add_items, cond, first_draft, new_list, put, rule

from kivi_ui.models import Role
from kivi_ui.rules import mining
from kivi_ui.rules.dsl import Definition, RuleSpec
from kivi_ui.rules.engine import Context, evaluate
from kivi_ui.rules.mining import candidate_rule, format_threshold, reason_code, rule_fields

# ---- Conversion ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (7.0, "7"),
        (0.842, "0.842"),
        (1e6, "1000000"),
        (-2.5, "-2.5"),
        (1 / 3, "0.333333"),
        (0.0, "0"),
        (1234.56789, "1234.57"),
        (-1e-7, "-0.0000001"),  # six significant digits, never "-0"
    ],
)
def test_thresholds_are_shown_without_exponents_or_trailing_zeros(value, text):
    assert format_threshold(value) == text


def test_rules_read_the_header_unless_it_cannot_be_a_field():
    fields = rule_fields(
        [
            ("c1", "年龄"),  # a positional SQL name: the header is what requests send
            ("age", "age"),
            ("a_b", "a b"),
            ("a_b_2", "a_b"),  # the header is another column's SQL name
            ("x", " x"),
            ("m", "model:X.score"),
            ("long", "L" * 200),
        ]
    )
    assert fields == {
        "c1": "年龄",
        "age": "age",
        "a_b": "a b",
        "a_b_2": "a_b_2",
        "x": "x",
        "m": "m",
        "long": "long",
    }


def test_reason_codes_name_the_field_and_the_risky_side():
    assert reason_code("inquiries_6m", "gt") == "INQUIRIES_6M_HIGH"
    assert reason_code("monthly income", "le") == "MONTHLY_INCOME_LOW"
    assert reason_code("年龄", "le") == "MINED_LOW"
    assert len(reason_code("x" * 200, "gt")) <= 64


def test_a_candidate_becomes_a_rule_of_the_strategy_language():
    high = candidate_rule("inquiries_6m", ">", 7.0, "近6月征信查询次数", "Credit inquiries (6m)")
    assert high == {
        "name": "近6月征信查询次数 > 7",
        "name_en": "Credit inquiries (6m) > 7",
        "enabled": True,
        "decision": "reject",
        "terminal": False,
        "reason": "INQUIRIES_6M_HIGH",
        "when": {"mode": "all", "items": [{"field": "inquiries_6m", "op": "gt", "value": 7}]},
    }
    assert isinstance(high["when"]["items"][0]["value"], int)

    low = candidate_rule("credit_utilization", "<=", 0.842)
    assert low["when"]["items"] == [{"field": "credit_utilization", "op": "le", "value": 0.842}]
    assert (low["name"], low["name_en"]) == ("credit_utilization ≤ 0.842", "credit_utilization ≤ 0.842")
    only_zh = candidate_rule("age", "<=", 25.0, "年龄")
    assert (only_zh["name"], only_zh["name_en"]) == ("年龄 ≤ 25", "年龄 ≤ 25")

    # Valid once the editor gives it a code, and it hits what kivi counted: ">" and "<=" with
    # missing values hitting neither side.
    for mined in (high, low):
        RuleSpec.model_validate(mined | {"code": "M01"})
    frame = pd.DataFrame({"x": [1.0, 2.0, 2.5, 3.0, np.nan]})
    for operator, expected in (
        (">", [False, False, True, True, False]),
        ("<=", [True, True, False, False, False]),
    ):
        spec = RuleSpec.model_validate(candidate_rule("x", operator, 2.0) | {"code": "M01"})
        hits = evaluate(Definition(rules=[spec]), frame, Context()).hits["M01"]
        assert hits.tolist() == expected, operator


# ---- Endpoint -----------------------------------------------------------------------------------


@pytest.fixture
def users(make_user, login) -> Sessions:
    """ana writes the strategy; bob, another analyst, only reads it."""
    for name in ("ana", "bob"):
        make_user(name, Role.analyst)
    return Sessions(login)


@pytest.fixture
def whitelist(users) -> dict:
    lst = new_list(users.ana, "wl_phone", kind="white", name="白名单").json()
    assert add_items(users.ana, lst, "13900000000").json()["added"] == 1
    return lst


def mining_frame(rows: int = 600) -> pd.DataFrame:
    """The loan sample with a numeric phone column, which rules check against a watchlist."""
    frame = loan_frame(rows=rows)
    frame["phone"] = 13_700_000_000 + np.arange(rows)
    return frame


def mine(c, version, **body):
    return c.post(f"{API}/strategy-versions/{version['id']}/mine", json=body)


def labels(frame: pd.DataFrame) -> pd.Series:
    return frame.target.astype(float)


def test_mining_finds_kivi_candidates_and_measures_them_against_the_version(users):
    frame = mining_frame()
    dataset = upload(users.ana, frame.to_csv(index=False).encode()).json()
    columns = {c["name"]: c for c in dataset["columns"]}
    age = columns["年龄"]["column_name"]
    _, v1 = first_draft(users.ana)
    put(users.ana, v1, rule("R01", cond("income", "lt", 4000)))

    response = mine(users.bob, v1, dataset_id=dataset["id"], min_lift=1.2, max_bins=4)
    assert response.status_code == 200, response.json()
    out = response.json()
    assert out["dataset"] == {"id": dataset["id"], "name": "loans"}
    assert (out["method"], out["max_bins"], out["min_hit_rate"], out["min_lift"]) == ("tree", 4, 0.01, 1.2)
    # Numeric feature columns only: not the id, the target, the dates or the text columns.
    assert sorted(out["columns"]) == sorted(["income", age, "phone"]) and out["skipped"] == []
    assert (out["rows"], out["known"]) == (600, 600)
    assert out["bad_rate"] == pytest.approx(frame.target.mean(), abs=1e-6)
    assert out["seconds"] >= 0 and out["baseline_error"] is None and out["missing_fields"] == []

    expected = rule_candidates(
        frame[["income", "年龄", "phone"]].rename(columns={"年龄": age}),
        labels(frame),
        columns=out["columns"],
        max_bins=4,
        min_lift=1.2,
    )
    candidates = out["candidates"]
    assert out["total"] == len(candidates) == len(expected) > 0
    assert [c["key"] for c in candidates] == list(expected.index)
    for c, (_, row) in zip(candidates, expected.iterrows(), strict=True):
        assert (c["column"], c["operator"], c["threshold"]) == (row.variable, row.operator, row.threshold)
        # The rule reads the header: 年龄, not its positional SQL name.
        assert c["field"] == ("年龄" if c["column"] == age else c["column"])
        assert (c["hits"], c["known"], c["bad"]) == (row.hits, row.known, row.event)
        assert c["bad_rate"] == pytest.approx(row.event_rate, abs=1e-6)
        assert c["lift"] == pytest.approx(row.lift, abs=1e-6)
        assert c["op"] == {">": "gt", "<=": "le"}[c["operator"]]
        assert c["rule"]["when"]["items"] == [
            {"field": c["field"], "op": c["op"], "value": pytest.approx(c["threshold"])}
        ]
    assert [c["lift"] for c in candidates] == sorted((c["lift"] for c in candidates), reverse=True)
    by_field = {c["field"]: c for c in candidates}
    assert "年龄" in by_field and age not in by_field
    assert by_field["年龄"]["label"] == "年龄" and by_field["年龄"]["rule"]["name"].startswith("年龄 ")

    # Against R01 (income < 4000 rejects): new hits are those R01 lets through.
    baseline = out["baseline"]
    r01 = frame.income < 4000
    assert baseline["approval_rate"] == pytest.approx((~r01).mean(), abs=1e-6)
    assert baseline["approved_bad_rate"] == pytest.approx(frame.target[~r01].mean(), abs=1e-6)
    for c in candidates:
        x = pd.to_numeric(frame[c["field"]])
        hit = (x > c["threshold"]) if c["operator"] == ">" else (x <= c["threshold"])
        new = hit & ~r01
        assert c["new_hits"] == new.sum(), c["key"]
        assert c["new_bad"] == frame.target[new].sum(), c["key"]
        assert c["new_bad_rate"] == (pytest.approx(frame.target[new].mean(), abs=1e-6) if new.any() else None)
        assert c["approval_rate_after"] == pytest.approx((~r01 & ~hit).mean(), abs=1e-6)
        shared = int((hit & r01).sum())
        assert c["overlaps"] == ([{"code": "R01", "hits": shared}] if shared else [])

    # Each converted rule, numbered and saved to the draft, backtests to the candidate's hits.
    mined = [
        RuleSpec.model_validate(c["rule"] | {"code": f"M{i:02d}"}).model_dump()
        for i, c in enumerate(candidates)
    ]
    assert put(users.ana, v1, rule("R01", cond("income", "lt", 4000)), *mined).status_code == 200
    backtest = users.ana.post(
        f"{API}/strategy-versions/{v1['id']}/backtest", json={"dataset_id": dataset["id"]}
    )
    hits = {r["code"]: r["hits"] for r in backtest.json()["backtest"]["summary"]["rules"]}
    assert [hits[f"M{i:02d}"] for i in range(len(candidates))] == [c["hits"] for c in candidates]


def test_mining_options_columns_and_identifiers(users, whitelist):
    frame = mining_frame()
    dataset = upload(users.ana, frame.to_csv(index=False).encode()).json()
    columns = {c["name"]: c["column_name"] for c in dataset["columns"]}
    listed = frame.index % 10 == 0
    assert add_items(users.ana, whitelist, *map(str, frame.phone[listed])).json()["added"] == listed.sum()
    _, v1 = first_draft(users.ana)
    w01 = rule("W01", cond("phone", "in_list", "WL_PHONE"), decision="pass", terminal=True)
    # R02 reads a field the dataset lacks: it never hits, and the response says so.
    put(users.ana, v1, w01, rule("R01", cond("income", "lt", 4000)), rule("R02", cond("tenure", "gt", 3)))

    # A field the version checks against a watchlist is an identifier: not searched by default.
    out = mine(users.ana, v1, dataset_id=dataset["id"], min_lift=1.2).json()
    age = columns["年龄"]
    assert sorted(out["columns"]) == sorted(["income", age]) and out["missing_fields"] == ["tenure"]
    # The whitelist passes its rows before R01 can reject them, and no new rule can change that.
    r01 = frame.income < 4000
    assert out["baseline"]["approval_rate"] == pytest.approx((~r01 | listed).mean(), abs=1e-6)
    assert out["candidates"]
    for c in out["candidates"]:
        x = frame[c["field"]]
        hit = (x > c["threshold"]) if c["operator"] == ">" else (x <= c["threshold"])
        assert c["new_hits"] == (hit & ~r01 & ~listed).sum(), c["key"]
        assert c["approval_rate_after"] == pytest.approx(((~r01 & ~hit) | listed).mean(), abs=1e-6)
        shared = {"W01": int((hit & listed).sum()), "R01": int((hit & r01).sum())}
        assert {o["code"]: o["hits"] for o in c["overlaps"]} == {k: n for k, n in shared.items() if n}

    # Named columns are searched as given, even an identifier; KS cut points differ from the tree's.
    only = mine(users.ana, v1, dataset_id=dataset["id"], columns=["income"], method="ks", min_lift=1.2).json()
    assert only["columns"] == ["income"] and {c["field"] for c in only["candidates"]} <= {"income"}
    expected = rule_candidates(frame[["income"]], labels(frame), method="ks", min_lift=1.2)
    assert [c["key"] for c in only["candidates"]] == list(expected.index)
    assert mine(users.ana, v1, dataset_id=dataset["id"], columns=["phone"], min_lift=0).status_code == 200

    # Strict thresholds can leave nothing.
    none = mine(users.ana, v1, dataset_id=dataset["id"], min_lift=50).json()
    assert none["candidates"] == [] and none["total"] == 0


def test_mining_without_a_baseline_and_its_errors(users):
    frame = mining_frame(rows=300)
    dataset = upload(users.ana, frame.to_csv(index=False).encode()).json()
    _, v1 = first_draft(users.ana)
    put(users.ana, v1, rule("R01", cond("model:RETAIL_APP.score", "lt", 500)))
    url = f"{API}/strategy-versions/{v1['id']}/mine"

    # The version cannot run (its model is not online): candidates still come, unmeasured.
    out = mine(users.ana, v1, dataset_id=dataset["id"], min_lift=1.2).json()
    assert out["baseline"] is None and out["baseline_error"] == "model_not_online"
    assert out["candidates"] and all(
        c["new_hits"] is None and c["approval_rate_after"] is None and c["overlaps"] == []
        for c in out["candidates"]
    )

    def error(body, status=400):
        response = users.ana.post(url, json=body)
        assert response.status_code == status, response.json()
        return response.json()

    base = {"dataset_id": dataset["id"]}
    assert error(base | {"columns": ["nope"]})["detail"] == {"columns": ["nope"]}
    assert error(base | {"columns": ["nope"]})["code"] == "unknown_column"
    assert error(base | {"columns": ["city", "income"]})["code"] == "column_not_numeric"
    assert error(base | {"columns": ["target"]})["code"] == "column_not_numeric"
    for bad in (
        {"method": "gini"},
        {"max_bins": 1},
        {"min_hit_rate": 1.5},
        {"min_lift": -1},
        {"columns": []},
    ):
        assert error(base | bad, 422)["code"] == "validation_error", bad
    assert error({"dataset_id": MISSING}, 404)["code"] == "dataset_not_found"
    assert users.ana.post(f"{API}/strategy-versions/{MISSING}/mine", json=base).status_code == 404

    # A dataset without a target column has nothing to learn from.
    users.ana.patch(f"{API}/datasets/{dataset['id']}", json={"clear": ["target_column"]})
    assert error(base)["code"] == "no_target"

    # A column without both outcomes among its labelled rows is skipped, or refused when named.
    sparse = frame.copy()
    sparse["rare"] = np.where(sparse.target == 1, np.nan, 1.0)
    other = upload(users.ana, sparse.to_csv(index=False).encode(), name="sparse").json()
    out = mine(users.ana, v1, dataset_id=other["id"], min_lift=1.2).json()
    rare = {"column": "rare", "field": "rare", "reason": "one_class"}
    assert out["skipped"] == [rare] and "rare" not in out["columns"]
    alone = error({"dataset_id": other["id"], "columns": ["rare"]})
    assert alone["code"] == "no_numeric_columns" and alone["detail"] == {"skipped": [rare]}


def test_mined_rules_on_non_ascii_headers_read_the_same_field_on_another_dataset(users):
    """Headers without ASCII letters get positional SQL names (c1, c2), which differ between
    datasets; the mined rule must read 年龄 wherever it runs, and in a live request."""
    frame = loan_frame(rows=600).rename(columns={"income": "月收入"})
    a = upload(users.ana, frame[["年龄", "月收入", "target"]].to_csv(index=False).encode(), name="a").json()
    other = loan_frame(rows=600, seed=11).rename(columns={"income": "月收入"})
    b = upload(users.ana, other[["月收入", "年龄", "target"]].to_csv(index=False).encode(), name="b").json()
    sql = {d["name"]: {c["name"]: c["column_name"] for c in d["columns"]} for d in (a, b)}
    assert sql["a"]["年龄"] == sql["b"]["月收入"]  # the same SQL name, a different column

    _, v1 = first_draft(users.ana)
    out = mine(users.ana, v1, dataset_id=a["id"], min_lift=1.2).json()
    candidates = out["candidates"]
    assert {c["field"] for c in candidates} <= {"年龄", "月收入"} and any(
        c["field"] == "年龄" for c in candidates
    )
    assert all(c["column"] == sql["a"][c["field"]] for c in candidates)

    mined = [c["rule"] | {"code": f"M{i:02d}"} for i, c in enumerate(candidates)]
    assert put(users.ana, v1, *mined).status_code == 200
    for dataset, data in ((a, frame), (b, other)):
        backtest = users.ana.post(
            f"{API}/strategy-versions/{v1['id']}/backtest", json={"dataset_id": dataset["id"]}
        )
        summary = backtest.json()["backtest"]["summary"]
        assert summary["missing_fields"] == []
        hits = {r["code"]: r["hits"] for r in summary["rules"]}
        for i, c in enumerate(candidates):
            x = data[c["field"]]
            assert (
                hits[f"M{i:02d}"]
                == ((x > c["threshold"]) if c["op"] == "gt" else (x <= c["threshold"])).sum()
            )
        if dataset is a:
            assert [hits[f"M{i:02d}"] for i in range(len(candidates))] == [c["hits"] for c in candidates]

    # A live request sends the header.
    young = next(c for c in candidates if c["field"] == "年龄")
    value = young["threshold"] + (1 if young["op"] == "gt" else 0)
    console = users.ana.post(f"{API}/strategy-versions/{v1['id']}/evaluate", json={"data": {"年龄": value}})
    assert console.json()["decision"] == "reject" and "年龄" not in console.json()["missing_fields"]


def test_infinite_values_skip_the_column_even_in_unlabelled_rows():
    rng = np.random.default_rng(5)
    y = pd.Series((rng.random(400) < 0.2).astype(float))
    y[::7] = np.nan  # unlabelled rows
    frame = pd.DataFrame({"score": np.where(y == 1, rng.normal(1, 1, 400), rng.normal(0, 1, 400))})
    frame["ratio"] = frame.score * 2
    frame.loc[7, "ratio"] = np.inf  # in an unlabelled row only
    assert np.isnan(y[7])
    with pytest.raises(ValueError):  # kivi refuses the column as a whole
        rule_candidates(frame[["ratio"]], y, columns=["ratio"])

    out = mining.mine(frame, y, ["score", "ratio"], min_lift=1.2)
    assert out["columns"] == ["score"]
    assert out["skipped"] == [{"column": "ratio", "field": "ratio", "reason": "infinite"}]
    assert out["candidates"] and {c["column"] for c in out["candidates"]} == {"score"}

    with pytest.raises(mining.MiningError) as refused:
        mining.mine(frame, y, ["ratio"])
    assert refused.value.code == "no_numeric_columns"


def test_only_the_returned_candidates_are_measured():
    frame = loan_frame(rows=600)
    y = frame.target.astype(float)
    every = mining.mine(frame, y, ["income", "年龄"], min_lift=1.0)
    assert every["total"] == len(every["candidates"]) >= 3
    first = mining.mine(frame, y, ["income", "年龄"], min_lift=1.0, limit=2)
    assert first["total"] == every["total"] and first["candidates"] == every["candidates"][:2]


# ---- Special codes ------------------------------------------------------------------------------


def test_a_rule_leaves_out_the_special_codes_on_its_risky_side():
    low = candidate_rule("bureau", "<=", 520.0, special=[-999.0, 9999.0, 300.5])
    assert low["when"]["items"] == [
        {"field": "bureau", "op": "le", "value": 520},
        {"field": "bureau", "op": "not_in", "value": [-999, 300.5]},
    ]
    assert isinstance(low["when"]["items"][1]["value"][0], int)
    high = candidate_rule("bureau", ">", 520.0, special=[-999.0, 9999.0])
    assert high["when"]["items"][1] == {"field": "bureau", "op": "not_in", "value": [9999]}
    # A code that cannot hit is not named; without codes the rule is as before.
    assert candidate_rule("bureau", ">", 520.0, special=[-999.0])["when"]["items"] == [
        {"field": "bureau", "op": "gt", "value": 520}
    ]
    assert mining.risky_codes("<=", 520.0, [9999.0, -999.0, -1.0]) == [-999.0, -1.0]

    frame = pd.DataFrame({"bureau": [-999.0, 400.0, 520.0, 600.0, 9999.0, np.nan]})
    for mined, expected in (
        (low, [False, True, True, False, False, False]),
        (high, [False, False, False, True, False, False]),
    ):
        spec = RuleSpec.model_validate(mined | {"code": "M01"})
        assert evaluate(Definition(rules=[spec]), frame, Context()).hits["M01"].tolist() == expected


def bureau_frame(rows: int = 900, seed: int = 7) -> pd.DataFrame:
    """A bureau score that falls as risk rises, with -999 for applicants without a bureau record
    (a risky group) and 9999 for a capped record."""
    rng = np.random.default_rng(seed)
    risk = rng.normal(size=rows)
    frame = pd.DataFrame({"target": (rng.random(rows) < 1 / (1 + np.exp(1.5 - 1.5 * risk))).astype(int)})
    frame["bureau"] = np.round(650 - 60 * risk + rng.normal(0, 25, rows))
    frame.loc[rng.random(rows) < 0.15, "bureau"] = -999
    frame.loc[rng.random(rows) < 0.05, "bureau"] = 9999
    frame.loc[frame.index % 50 == 0, "bureau"] = np.nan
    return frame


def test_special_codes_stay_out_of_the_fit_and_the_hits():
    frame = bureau_frame()
    y = frame.target.astype(float)
    special = {"bureau": [9999.0, -999.0]}
    out = mining.mine(frame, y, ["bureau"], min_lift=1.0, special=special)
    expected = rule_candidates(frame[["bureau"]], y, min_lift=1.0, special=special)
    assert out["special"] == {"bureau": [-999.0, 9999.0]}
    assert [c["key"] for c in out["candidates"]] == list(expected.index) and len(expected) > 0
    coded = frame.bureau.isin([-999, 9999])
    for c, (_, row) in zip(out["candidates"], expected.iterrows(), strict=True):
        assert (c["hits"], c["bad"]) == (row.hits, row.event)
        # Every threshold lies among real scores: -999 is on the low side, 9999 on the high.
        assert c["special"] == ([-999.0] if c["operator"] == "<=" else [9999.0])
        spec = RuleSpec.model_validate(c["rule"] | {"code": "M01"})
        hits = evaluate(Definition(rules=[spec]), frame, Context()).hits["M01"]
        assert hits.sum() == c["hits"] and not hits[coded].any()

    # Without the codes, -999 reads as the lowest score of all.
    plain = mining.mine(frame, y, ["bureau"], min_lift=1.0)
    assert plain["special"] == {}
    low = next(c for c in plain["candidates"] if c["operator"] == "<=")
    assert low["hits"] >= (frame.bureau == -999).sum() and low["rule"]["when"]["items"][1:] == []

    # A column whose fitted rows (not missing, not special) hold one class only is skipped.
    frame["rare"] = np.where(frame.target == 1, -999.0, 1.0)
    out = mining.mine(frame, y, ["bureau", "rare"], min_lift=1.0, special={"rare": [-999.0]})
    assert out["skipped"] == [{"column": "rare", "field": "rare", "reason": "one_class"}]
    assert out["special"] == {}  # codes of a column that is not searched are dropped
    assert "rare" in mining.mine(frame, y, ["rare"], min_lift=0)["columns"]


def test_mining_picks_columns_and_reads_special_codes_from_indicators(users, whitelist):
    frame = mining_frame().join(bureau_frame(rows=600, seed=11)[["bureau"]])
    dataset = upload(users.ana, frame.to_csv(index=False).encode()).json()
    sql = {c["name"]: c["column_name"] for c in dataset["columns"]}
    _, v1 = first_draft(users.ana)
    put(users.ana, v1, rule("W01", cond("phone", "in_list", "WL_PHONE"), decision="pass", terminal=True))

    # The bureau indicator's default scheme says -999 is special.
    imported = users.ana.post(
        f"{API}/indicators/import", json={"dataset_id": dataset["id"], "columns": ["bureau"]}
    )
    assert imported.status_code == 201, imported.json()
    bureau = imported.json()[0]
    spec = {"method": "quantile", "bins": 5, "special": [-999]}
    scheme = users.ana.post(f"{API}/indicators/{bureau['id']}/schemes", json={"name": "codes", "spec": spec})
    assert scheme.status_code == 201, scheme.json()

    response = users.bob.get(f"{API}/strategy-versions/{v1['id']}/mine/columns?dataset_id={dataset['id']}")
    assert response.status_code == 200, response.json()
    columns = {c["column"]: c for c in response.json()}
    # Numeric features in the dataset's order; the watchlisted phone is not searched by default.
    assert list(columns) == ["income", sql["年龄"], "phone", "bureau"]
    assert columns["bureau"] == {
        "column": "bureau",
        "field": "bureau",
        "label": bureau["name"],
        "label_en": None,
        "special": [-999.0],
        "default": True,
    }
    assert columns["phone"]["default"] is False and columns["phone"]["special"] == []
    assert columns[sql["年龄"]]["field"] == "年龄"
    missing = users.bob.get(f"{API}/strategy-versions/{v1['id']}/mine/columns?dataset_id={MISSING}")
    assert missing.status_code == 404

    # The default search uses the indicator's codes.
    out = mine(users.bob, v1, dataset_id=dataset["id"], min_lift=1.0).json()
    assert sorted(out["columns"]) == sorted(["income", sql["年龄"], "bureau"])
    assert out["special"] == {"bureau": [-999.0]}

    # A picked column with the request's codes on top of the indicator's.
    out = mine(
        users.bob, v1, dataset_id=dataset["id"], columns=["bureau"], special=[9999], min_lift=1.0
    ).json()
    assert out["columns"] == ["bureau"] and out["special"] == {"bureau": [-999.0, 9999.0]}
    expected = rule_candidates(
        frame[["bureau"]], labels(frame), min_lift=1.0, special={"bureau": [-999.0, 9999.0]}
    )
    candidates = out["candidates"]
    assert [c["key"] for c in candidates] == list(expected.index) and len(candidates) > 0
    assert all(c["rule"]["when"]["items"][1]["op"] == "not_in" for c in candidates)

    # Saved to the draft, the mined rules backtest to the candidates' hits: no special row hits.
    mined = [c["rule"] | {"code": f"M{i:02d}"} for i, c in enumerate(candidates)]
    assert put(users.ana, v1, *mined).status_code == 200
    backtest = users.ana.post(
        f"{API}/strategy-versions/{v1['id']}/backtest", json={"dataset_id": dataset["id"]}
    )
    hits = {r["code"]: r["hits"] for r in backtest.json()["backtest"]["summary"]["rules"]}
    assert [hits[f"M{i:02d}"] for i in range(len(candidates))] == [c["hits"] for c in candidates]

    for bad in (["-999?"], [1e16], list(range(21))):
        response = users.bob.post(
            f"{API}/strategy-versions/{v1['id']}/mine", json={"dataset_id": dataset["id"], "special": bad}
        )
        assert response.status_code == 422, bad
