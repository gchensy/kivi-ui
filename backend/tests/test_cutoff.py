"""Cut-off analysis of a model version: kivi's cutoff_table on the version's score."""

import uuid
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from conftest import loan_csv, loan_frame, upload
from kivi.strategy import cutoff_table

from kivi_ui import jobs
from kivi_ui.analytics import cutoff
from kivi_ui.analytics.training import score_frame
from kivi_ui.data import store
from kivi_ui.models import Dataset, Role
from kivi_ui.rules.dsl import Definition
from kivi_ui.rules.engine import Context, ModelRuntime, evaluate

API = "/api/v1"
FEATURES = ["income", "city", "年龄"]
SCORE = "model:RETAIL_APP.score"
MISSING = "00000000-0000-0000-0000-000000000000"


def csv(frame: pd.DataFrame) -> bytes:
    return frame.to_csv(index=False).encode()


def act(c, path: str, version: dict, action: str) -> dict:
    response = c.post(f"{API}/{path}/{version['id']}/{action}", json={"comment": ""})
    assert response.status_code == 200, (action, response.json())
    return response.json()


@pytest.fixture
def setup(make_user, login):
    """RETAIL_APP trained on 600 loans over six months (three out of time)."""
    make_user("ana")
    make_user("root", Role.admin)
    ana, root = login("ana"), login("root")
    dataset = upload(ana, loan_csv(rows=600)).json()
    indicators = ana.post(f"{API}/indicators/import", json={"dataset_id": dataset["id"], "columns": FEATURES})
    assert indicators.status_code == 201, indicators.json()
    model = ana.post(f"{API}/models", json={"code": "retail_app", "name": "零售申请评分卡"}).json()
    body = {"dataset_id": dataset["id"], "indicator_ids": [i["id"] for i in indicators.json()], "config": {}}
    created = ana.post(f"{API}/models/{model['id']}/versions", json=body)
    assert created.status_code == 201, created.json()
    assert jobs.run_pending() == 1
    version = ana.get(f"{API}/model-versions/{created.json()['id']}").json()
    assert version["status"] == "draft"
    ids = [i["id"] for i in indicators.json()]
    return SimpleNamespace(ana=ana, root=root, dataset=dataset, model=model, version=version, indicators=ids)


def run(c, version: dict, **body):
    return c.post(f"{API}/model-versions/{version['id']}/cutoffs", json=body)


def scored(db, dataset: dict, version: dict, months: list[str] | None = None):
    """Labelled rows of `dataset` with the version's score, computed independently of the route."""
    ds = db.get(Dataset, uuid.UUID(dataset["id"]))
    by_header = {c.name: c.column_name for c in ds.columns}
    inputs = {f["column"]: by_header[f["header"]] for f in version["result"]["features"]}
    frame = store.read_columns(db, ds, [c.column_name for c in ds.columns])
    y = store.labels(ds, frame)
    keep = y.notna()
    if months:
        keep &= pd.to_datetime(frame[ds.date_column]).dt.strftime("%Y-%m").isin(months)
    frame, y = frame[keep].reset_index(drop=True), y[keep].astype(int).reset_index(drop=True)
    x = pd.DataFrame({c: frame[s] for c, s in inputs.items()})
    return frame, x, y, score_frame(version["result"], x)["score"]


def expected(score: pd.Series, y: pd.Series, thresholds: list[int], **amounts) -> pd.DataFrame:
    """kivi's table on the negated score, indexed by the whole-point threshold."""
    table = cutoff_table(
        -score.astype(float), y, cutoffs=[-float(t) for t in sorted(thresholds, reverse=True)], **amounts
    )
    table.index = [int(round(-c)) for c in table.index]
    return table.sort_index()


def test_the_table_is_kivis_on_the_negated_score(setup, db):
    got = run(setup.ana, setup.version, cutoffs=5, thresholds=[555])
    assert got.status_code == 200, got.json()
    body = got.json()
    _, _, y, score = scored(db, setup.dataset, setup.version)
    assert (body["rows"], body["bad"], body["unlabelled"]) == (600, int(y.sum()), 0)
    assert body["score_range"] == [int(score.min()), int(score.max())]
    assert body["model"] == {"code": "RETAIL_APP", "version": 1} and body["current"] == []
    quantiles = cutoff.quantile_thresholds(score, 5)
    thresholds = sorted({*quantiles, 555})
    rows = body["cutoffs"]
    assert [r["threshold"] for r in rows] == thresholds
    assert rows[0]["threshold"] == int(score.min()) and rows[0]["approval_rate"] == 1  # the last kivi cut-off
    table = expected(score, y, thresholds)
    for r in rows:
        t = table.loc[r["threshold"]]
        assert r["approved"] == t.approved and r["approved_bad"] == t.approved_event
        assert r["declined"] == 600 - t.approved
        assert r["approval_rate"] == pytest.approx(t.approval_rate, abs=1e-6)
        assert r["declined_bad_share"] == pytest.approx(t.rejected_event_share, abs=1e-6)
        assert r["declined_good_share"] == pytest.approx(t.rejected_non_event_share, abs=1e-6)
        if t.approved:
            assert r["approved_bad_rate"] == pytest.approx(t.approved_event_rate, abs=1e-6)
        assert r["current"] is False and "profit" not in r

    # kivi's own quantile cut-offs give the same rows: the whole-point mapping loses nothing.
    own = cutoff_table(-score.astype(float), y, cutoffs=5)
    assert sorted(own.approved.tolist()) == sorted(r["approved"] for r in rows if r["threshold"] in quantiles)


def test_a_threshold_declines_exactly_what_the_rule_hits(setup, db):
    """`model:RETAIL_APP.score lt X`, run by the rule engine on the same rows, declines each row's count."""
    body = run(setup.ana, setup.version, cutoffs=10).json()
    _, x, y, score = scored(db, setup.dataset, setup.version)
    v = setup.version
    ctx = Context(models={"RETAIL_APP": ModelRuntime("RETAIL_APP", v["id"], v["version"], v["result"])})
    ties = 0
    for row in body["cutoffs"]:
        rule = {"code": "R01", "name": "score", "decision": "reject"}
        rule["when"] = {"mode": "all", "items": [{"field": SCORE, "op": "lt", "value": row["threshold"]}]}
        hit = evaluate(Definition.model_validate({"rules": [rule]}), x, ctx).hits["R01"]
        assert int(hit.sum()) == row["declined"], row
        assert int(y[~hit].sum()) == row["approved_bad"], row
        on_boundary = score == row["threshold"]
        assert not hit[on_boundary].any()  # a score equal to the threshold is approved
        ties += int(on_boundary.sum())
    assert ties  # quantile thresholds sit on observed scores, so the boundary was exercised


def test_revenue_loss_and_profit(setup, db):
    frame = loan_frame(rows=600)
    rng = np.random.default_rng(5)
    frame["fee"] = np.round(rng.uniform(50, 150, len(frame)), 2)
    frame["lost"] = np.where(frame.target == 1, np.round(rng.uniform(500, 1500, len(frame)), 2), 0.0)
    other = upload(setup.ana, csv(frame), name="with amounts").json()
    got = run(setup.ana, setup.version, dataset_id=other["id"], cutoffs=8, revenue="fee", loss="lost")
    assert got.status_code == 200, got.json()
    body = got.json()
    assert (body["revenue"], body["loss"], body["periods"]) == ("fee", "lost", {})  # not the training set
    raw, _, y, score = scored(db, other, setup.version)
    thresholds = [r["threshold"] for r in body["cutoffs"]]
    table = expected(score, y, thresholds, revenue=raw["fee"], loss=raw["lost"])
    for r in body["cutoffs"]:
        t = table.loc[r["threshold"]]
        assert r["approved_revenue"] == pytest.approx(t.approved_revenue, abs=0.01)
        assert r["approved_loss"] == pytest.approx(t.approved_loss, abs=0.01)
        assert r["profit"] == pytest.approx(t.profit, abs=0.01)
    assert body["best_profit"] == int(table.profit.idxmax())

    # Amounts must be numeric, finite and non-negative on every counted row.
    assert (
        run(setup.ana, setup.version, dataset_id=other["id"], revenue="city").json()["code"] == "not_numeric"
    )
    assert (
        run(setup.ana, setup.version, dataset_id=other["id"], loss="nope").json()["code"] == "unknown_column"
    )
    frame.loc[3, "fee"] = -1
    frame.loc[7, "lost"] = np.nan
    broken = upload(setup.ana, csv(frame), name="broken amounts").json()
    for role, column in (("revenue", "fee"), ("loss", "lost")):
        got = run(setup.ana, setup.version, dataset_id=broken["id"], **{role: column})
        assert got.status_code == 422 and got.json()["code"] == "invalid_amounts"
        assert got.json()["detail"] == {"column": column, "rows": 1}


def test_month_ranges_and_unlabelled_rows(setup, db):
    body = run(setup.ana, setup.version).json()
    assert body["months"] == [f"2026-0{m}" for m in range(1, 7)]
    assert body["periods"] == {"train": ["2026-01", "2026-03"], "oot": ["2026-04", "2026-06"]}
    oot = run(setup.ana, setup.version, start="2026-04", end="2026-06", cutoffs=5).json()
    _, _, y, score = scored(db, setup.dataset, setup.version, ["2026-04", "2026-05", "2026-06"])
    assert (oot["start"], oot["end"], oot["rows"], oot["bad"]) == ("2026-04", "2026-06", len(y), int(y.sum()))
    table = expected(score, y, [r["threshold"] for r in oot["cutoffs"]])
    assert [r["approved"] for r in oot["cutoffs"]] == table.approved.tolist()
    assert run(setup.ana, setup.version, start="2026-13").status_code == 422

    # Rows whose outcome is not known yet are left out and counted.
    frame = loan_frame(rows=600)
    frame.loc[frame.index % 4 == 0, "target"] = np.nan
    partial = upload(setup.ana, csv(frame), name="partial").json()
    got = run(setup.ana, setup.version, dataset_id=partial["id"]).json()
    assert (got["rows"], got["unlabelled"]) == (450, 150)
    # Only the rows of the chosen months count, labelled or not.
    months = frame.apply_date.str[:7].between("2026-04", "2026-06")
    got = run(setup.ana, setup.version, dataset_id=partial["id"], start="2026-04", end="2026-06").json()
    assert (got["rows"], got["unlabelled"]) == (
        int((months & frame.target.notna()).sum()),
        int((months & frame.target.isna()).sum()),
    )

    # A range needs a date column, and the rows in it need both outcomes.
    setup.ana.patch(f"{API}/datasets/{partial['id']}", json={"clear": ["date_column"]})
    got = run(setup.ana, setup.version, dataset_id=partial["id"], start="2026-01")
    assert got.status_code == 400 and got.json()["code"] == "no_date_column"
    frame = loan_frame(rows=600)
    frame.loc[frame.apply_date.str.startswith("2026-02"), "target"] = 0
    goods = upload(setup.ana, csv(frame), name="goods in feb").json()
    got = run(setup.ana, setup.version, dataset_id=goods["id"], start="2026-02", end="2026-02")
    assert got.status_code == 400 and got.json()["code"] == "cutoff_labels"


def test_errors(setup):
    ana = setup.ana
    assert run(ana, {"id": MISSING}).json()["code"] == "version_not_found"
    assert run(ana, setup.version, dataset_id=MISSING).json()["code"] == "dataset_not_found"
    assert run(ana, setup.version, cutoffs=1).status_code == 422
    assert run(ana, setup.version, thresholds=[10**400]).status_code == 422  # not a 500 on float()
    lacking = upload(ana, csv(loan_frame(rows=120).drop(columns=["年龄"])), name="no age").json()
    got = run(ana, setup.version, dataset_id=lacking["id"])
    assert got.status_code == 400 and got.json() == got.json() | {"code": "missing_columns"}
    assert got.json()["detail"] == {"columns": ["年龄"]}
    unlabelled = upload(ana, loan_csv(rows=120), name="unlabelled").json()
    ana.patch(f"{API}/datasets/{unlabelled['id']}", json={"clear": ["target_column"]})
    assert run(ana, setup.version, dataset_id=unlabelled["id"]).json()["code"] == "no_target"
    # A version still training has no scores yet.
    body = {"dataset_id": setup.dataset["id"], "indicator_ids": setup.indicators, "config": {}}
    pending = ana.post(f"{API}/models/{setup.model['id']}/versions", json=body).json()
    got = run(ana, pending)
    assert got.status_code == 409 and got.json()["code"] == "invalid_transition"


def test_the_cut_off_of_an_online_strategy_is_marked(setup):
    ana, root = setup.ana, setup.root
    for c, action in ((ana, "submit"), (root, "approve"), (root, "online")):
        act(c, "model-versions", setup.version, action)
    strategy = ana.post(f"{API}/strategies", json={"code": "retail_apply", "name": "准入"}).json()
    draft = strategy["versions"][0]

    def rule(code, *items, decision="reject", enabled=True):
        return {
            "code": code,
            "name": f"rule {code}",
            "name_en": f"Rule {code}",
            "decision": decision,
            "enabled": enabled,
            "when": {"mode": "all", "items": list(items)},
        }

    def cond(field, op, value):
        return {"field": field, "op": op, "value": value}

    rules = [
        rule("R01", cond(SCORE, "lt", 560)),
        rule("R02", cond(SCORE, "le", 600.5), cond("city", "eq", "east")),  # narrowed by city
        rule("R03", cond(SCORE, "lt", 700), decision="review"),  # not a decline
        rule("R04", cond(SCORE, "lt", 650), enabled=False),
        rule("R05", cond("model:RETAIL_APP.prob", "gt", 0.5)),
    ]
    saved = ana.put(f"{API}/strategy-versions/{draft['id']}", json={"definition": {"rules": rules}})
    assert saved.status_code == 200, saved.json()
    for c, action in ((ana, "submit"), (root, "approve"), (root, "online")):
        act(c, "strategy-versions", draft, action)

    body = run(ana, setup.version, cutoffs=4).json()
    assert body["current"] == [
        {
            "strategy": "RETAIL_APPLY",
            "version": 1,
            "rule": "R01",
            "name": "rule R01",
            "name_en": "Rule R01",
            "decision": "reject",
            "op": "lt",
            "value": 560,
            "threshold": 560,
            "simple": True,
        },
        {
            "strategy": "RETAIL_APPLY",
            "version": 1,
            "rule": "R02",
            "name": "rule R02",
            "name_en": "Rule R02",
            "decision": "reject",
            "op": "le",
            "value": 600.5,
            "threshold": 601,  # score <= 600.5 declines whole points below 601
            "simple": False,
        },
    ]
    marked = {r["threshold"] for r in body["cutoffs"] if r["current"]}
    assert marked == {560, 601}


def line_rule(code, *items, decision="reject", enabled=True) -> dict:
    return {
        "code": code,
        "name": code,
        "decision": decision,
        "enabled": enabled,
        "when": {"mode": "all", "items": list(items)},
    }


def score_is(op, value) -> dict:
    return {"field": SCORE, "op": op, "value": value}


def lines(default: str, *rules, lowest=None, highest=None) -> list[tuple]:
    definition = Definition.model_validate({"default_decision": default, "rules": list(rules)})
    found = cutoff.current_rules(definition, "RETAIL_APP", lowest=lowest, highest=highest)
    return [(r["rule"], r["decision"], r["threshold"], r["simple"]) for r in found]


def test_a_decline_line_is_found_however_it_is_written():
    # A pass rule declines what it misses, when the default decision is reject.
    assert lines("reject", line_rule("P01", score_is("ge", 580), decision="pass")) == [
        ("P01", "pass", 580, True)
    ]
    assert lines("reject", line_rule("P01", score_is("gt", 579.5), decision="pass")) == [
        ("P01", "pass", 580, True)
    ]
    east = {"field": "city", "op": "eq", "value": "east"}
    assert lines("reject", line_rule("P01", score_is("ge", 580), east, decision="pass")) == [
        ("P01", "pass", 580, False)
    ]
    # With another default, a pass rule draws no line; nor does a pass rule on the wrong side.
    assert lines("pass", line_rule("P01", score_is("ge", 580), decision="pass")) == []
    assert lines("review", line_rule("P01", score_is("ge", 580), decision="pass")) == []
    assert lines("reject", line_rule("P01", score_is("lt", 580), decision="pass")) == []
    assert lines("reject", line_rule("R01", score_is("ge", 580))) == []

    # A between reject rule declines up to its top; it is a plain line when it starts at the bottom.
    band = line_rule("R01", score_is("between", [300, 549.5]))
    assert lines("pass", band, lowest=320) == [("R01", "reject", 550, True)]
    assert lines("pass", band, lowest=300) == [("R01", "reject", 550, True)]
    assert lines("pass", band, lowest=299) == [("R01", "reject", 550, False)]
    assert lines("pass", band) == [("R01", "reject", 550, False)]  # the scores' range is unknown
    # A between pass rule declines below its bottom, plainly when it reaches the top.
    top = line_rule("P01", score_is("between", [580, 1000]), decision="pass")
    assert lines("reject", top, highest=990) == [("P01", "pass", 580, True)]
    assert lines("reject", top, highest=1001) == [("P01", "pass", 580, False)]
    assert lines(
        "reject", line_rule("P01", score_is("between", [579.2, 1000]), decision="pass"), highest=900
    ) == [("P01", "pass", 580, True)]

    # Disabled and review rules draw nothing; every line of a version is listed.
    assert lines(
        "reject",
        line_rule("R01", score_is("lt", 500), enabled=False),
        line_rule("R02", score_is("lt", 500), decision="review"),
        line_rule("R03", score_is("le", 520)),
        line_rule("P01", score_is("ge", 560), decision="pass"),
    ) == [("R03", "reject", 521, True), ("P01", "pass", 560, True)]


def test_pass_and_between_lines_of_online_strategies_are_marked(setup, db):
    ana, root = setup.ana, setup.root
    for c, action in ((ana, "submit"), (root, "approve"), (root, "online")):
        act(c, "model-versions", setup.version, action)
    _, x, y, score = scored(db, setup.dataset, setup.version)
    low, middle = int(score.min()), int(score.median())

    def online(code: str, definition: dict) -> None:
        strategy = ana.post(f"{API}/strategies", json={"code": code, "name": code}).json()
        draft = strategy["versions"][0]
        saved = ana.put(f"{API}/strategy-versions/{draft['id']}", json={"definition": definition})
        assert saved.status_code == 200, saved.json()
        for c, action in ((ana, "submit"), (root, "approve"), (root, "online")):
            act(c, "strategy-versions", draft, action)

    # Approve from the median up, decline the rest by default.
    approve = {
        "default_decision": "reject",
        "rules": [line_rule("P01", score_is("ge", middle), decision="pass")],
    }
    online("approve_up", approve)
    # Decline a band that starts below every score: a line at 'low + 10'.
    band = {"rules": [line_rule("R01", score_is("between", [low - 50, low + 9.5]))]}
    online("band", band)

    body = run(ana, setup.version, cutoffs=4).json()
    found = {(c["strategy"], c["rule"]): c for c in body["current"]}
    assert found[("APPROVE_UP", "P01")] | {"strategy": None} == {
        "strategy": None,
        "version": 1,
        "rule": "P01",
        "name": "P01",
        "name_en": None,
        "decision": "pass",
        "op": "ge",
        "value": middle,
        "threshold": middle,
        "simple": True,
    }
    line = found[("BAND", "R01")]
    assert (line["op"], line["value"], line["threshold"], line["simple"]) == (
        "between",
        [low - 50, low + 9.5],
        low + 10,
        True,
    )
    assert {r["threshold"] for r in body["cutoffs"] if r["current"]} == {middle, low + 10}

    # The engine declines exactly the rows the table counts at each line.
    v = setup.version
    ctx = Context(models={"RETAIL_APP": ModelRuntime("RETAIL_APP", v["id"], v["version"], v["result"])})
    rows = {r["threshold"]: r for r in body["cutoffs"]}
    for definition, threshold in ((approve, middle), (band, low + 10)):
        declined = evaluate(Definition.model_validate(definition), x, ctx).decision == "reject"
        assert int(declined.sum()) == rows[threshold]["declined"]
        assert int(y[~declined].sum()) == rows[threshold]["approved_bad"]


@pytest.mark.parametrize(
    ("op", "value", "threshold"), [("lt", 520, 520), ("lt", 520.2, 521), ("le", 520, 521), ("le", 519.9, 520)]
)
def test_decline_threshold(op, value, threshold):
    scores = np.arange(500, 540)
    declined = scores < value if op == "lt" else scores <= value
    assert cutoff.decline_threshold(op, value) == threshold
    assert np.array_equal(declined, scores < threshold)


def test_grades_on_a_labelled_sample(setup, db):
    from kivi_ui.analytics.grades import grade_table

    url = f"{API}/model-versions/{setup.version['id']}/grades"
    body = setup.ana.post(url, json={}).json()
    _, x, y, _ = scored(db, setup.dataset, setup.version)
    probability = score_frame(setup.version["result"], x)["probability"]
    assert (body["rows"], body["bad"], body["unlabelled"]) == (len(y), int(y.sum()), 0)
    assert body["grades"] == grade_table(probability, y)
    assert [g["grade"] for g in body["grades"]] == list("ABCDEFGH")
    assert body["periods"]["train"] and body["significance"] == 0.05

    oot = setup.ana.post(url, json={"start": "2026-04", "end": "2026-06"}).json()
    months = ["2026-04", "2026-05", "2026-06"]
    _, x, y, _ = scored(db, setup.dataset, setup.version, months)
    assert oot["grades"] == grade_table(score_frame(setup.version["result"], x)["probability"], y)
    assert setup.ana.post(f"{API}/model-versions/{MISSING}/grades", json={}).status_code == 404


def test_grades_need_labelled_rows_but_not_bads(setup, monkeypatch):
    url = f"{API}/model-versions/{setup.version['id']}/grades"
    # Every applicant good, as in recent months whose bads have not shown yet.
    monkeypatch.setattr(store, "labels", lambda dataset, frame: pd.Series(0.0, index=frame.index))
    body = setup.ana.post(url, json={}).json()
    assert body["rows"] > 0 and body["bad"] == 0 and body["bad_rate"] == 0
    used = [g for g in body["grades"] if g["count"]]
    assert used and all(g["bad"] == 0 and g["p_value"] is not None and not g["underestimated"] for g in used)
    # Cut-offs rank goods against bads, so they still need both.
    assert run(setup.ana, setup.version).json()["code"] == "cutoff_labels"

    monkeypatch.setattr(store, "labels", lambda dataset, frame: pd.Series(np.nan, index=frame.index))
    assert setup.ana.post(url, json={}).json()["code"] == "no_labelled_rows"
