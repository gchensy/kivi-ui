"""AUC intervals of a version and DeLong's comparison with a baseline: kivi's numbers on the same rows."""

import uuid
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from conftest import loan_csv, loan_frame, upload
from kivi.metrics import delong_test, ks, roc_auc_interval
from sqlalchemy import func, select

from kivi_ui import jobs
from kivi_ui.analytics import metrics
from kivi_ui.analytics.training import score_frame
from kivi_ui.data import store
from kivi_ui.models import AuditLog, Dataset, Role

API = "/api/v1"
FEATURES = ["income", "city", "年龄"]
MISSING = "00000000-0000-0000-0000-000000000000"
OOT = ["2026-04", "2026-05", "2026-06"]


def csv(frame: pd.DataFrame) -> bytes:
    return frame.to_csv(index=False).encode()


def act(c, version: dict, action: str) -> None:
    response = c.post(f"{API}/model-versions/{version['id']}/{action}", json={"comment": ""})
    assert response.status_code == 200, (action, response.json())


def train(c, model: dict, dataset: dict, indicators: list[str]) -> dict:
    body = {"dataset_id": dataset["id"], "indicator_ids": indicators, "config": {}}
    created = c.post(f"{API}/models/{model['id']}/versions", json=body)
    assert created.status_code == 201, created.json()
    assert jobs.run_pending() == 1
    version = c.get(f"{API}/model-versions/{created.json()['id']}").json()
    assert version["status"] == "draft", version["error"]
    return version


@pytest.fixture
def setup(make_user, login):
    """RETAIL_APP v1 on all three inputs and v2 on income alone, and CHALLENGER v1 on age alone,
    trained on 600 loans over six months (three out of time). Nothing is online yet."""
    make_user("ana")
    make_user("root", Role.admin)
    ana, root = login("ana"), login("root")
    dataset = upload(ana, loan_csv(rows=600)).json()
    imported = ana.post(f"{API}/indicators/import", json={"dataset_id": dataset["id"], "columns": FEATURES})
    assert imported.status_code == 201, imported.json()
    ids = {i["name"]: i["id"] for i in imported.json()}
    model = ana.post(f"{API}/models", json={"code": "retail_app", "name": "零售申请评分卡"}).json()
    v1 = train(ana, model, dataset, list(ids.values()))
    v2 = train(ana, model, dataset, [ids["income"]])
    other = ana.post(f"{API}/models", json={"code": "challenger", "name": "挑战者"}).json()
    challenger = train(ana, other, dataset, [ids["年龄"]])
    return SimpleNamespace(
        ana=ana, root=root, dataset=dataset, model=model, v1=v1, v2=v2, challenger=challenger, indicators=ids
    )


def online(setup, version: dict) -> None:
    act(setup.ana, version, "submit")
    act(setup.root, version, "approve")
    act(setup.root, version, "online")


def run(c, version: dict, **body):
    return c.post(f"{API}/model-versions/{version['id']}/compare", json=body)


def probabilities(db, dataset: dict, versions: list[dict], months: list[str] | None = None):
    """Labelled rows of `dataset` and each version's probability, computed independently of the route."""
    ds = db.get(Dataset, uuid.UUID(dataset["id"]))
    by_header = {c.name: c.column_name for c in ds.columns}
    frame = store.read_columns(db, ds, [c.column_name for c in ds.columns])
    y = store.labels(ds, frame)
    keep = y.notna()
    if months:
        keep &= pd.to_datetime(frame[ds.date_column]).dt.strftime("%Y-%m").isin(months)
    frame, y = frame[keep].reset_index(drop=True), y[keep].astype(int).reset_index(drop=True)
    out = []
    for v in versions:
        x = pd.DataFrame({f["column"]: frame[by_header[f["header"]]] for f in v["result"]["features"]})
        out.append(score_frame(v["result"], x)["probability"])
    return y, out


def check_side(side: dict, version: dict, code: str, p: pd.Series, y: pd.Series, level: float) -> None:
    assert (side["id"], side["model_id"], side["code"]) == (version["id"], version["model_id"], code)
    assert (side["version"], side["status"]) == (version["version"], version["status"])
    interval = roc_auc_interval(p, y, level=level).loc["auc"]
    assert side["auc"] == pytest.approx(interval.estimate, abs=1e-4)
    assert side["auc_se"] == pytest.approx(interval.se, abs=1e-6)
    assert side["auc_lower"] == pytest.approx(interval.lower, abs=1e-4)
    assert side["auc_upper"] == pytest.approx(interval.upper, abs=1e-4)
    assert side["gini"] == pytest.approx(2 * interval.estimate - 1, abs=1e-4)
    assert side["ks"] == pytest.approx(ks(p, y), abs=1e-4)


def check_delong(body: dict, current: pd.Series, new: pd.Series, y: pd.Series, level: float) -> None:
    test = delong_test(current, new, y, level=level)
    got = body["delong"]
    for key in ("difference", "se", "lower", "upper"):
        assert got[key] == pytest.approx(test[key], abs=1e-6), key
    assert got["z"] == pytest.approx(test["z"], abs=1e-4)
    assert got["p_value"] == pytest.approx(test["p_value"], rel=1e-3)
    assert body["baseline"]["auc"] == pytest.approx(test["current_auc"], abs=1e-4)
    assert body["version"]["auc"] == pytest.approx(test["new_auc"], abs=1e-4)
    # The verdict reads the interval of the difference, which excludes 0 exactly when p < 1 - level.
    expected = "better" if test["lower"] > 0 else "worse" if test["upper"] < 0 else "same"
    assert body["verdict"] == expected
    assert (body["verdict"] != "same") == (test["p_value"] < 1 - level)


def test_the_numbers_are_kivis_on_the_same_rows(setup, db):
    online(setup, setup.v1)
    v1 = setup.ana.get(f"{API}/model-versions/{setup.v1['id']}").json()
    got = run(setup.ana, setup.v2)  # the default baseline: the model's online version
    assert got.status_code == 200, got.json()
    body = got.json()
    y, (current, new) = probabilities(db, setup.dataset, [v1, setup.v2])
    assert (body["rows"], body["bad"], body["unlabelled"], body["level"]) == (600, int(y.sum()), 0, 0.95)
    assert body["bad_rate"] == pytest.approx(y.mean(), abs=1e-6)
    assert body["dataset"] == {"id": setup.dataset["id"], "name": setup.dataset["name"]}
    assert (body["start"], body["end"]) == (None, None)
    assert body["months"] == [f"2026-0{m}" for m in range(1, 7)]
    assert body["periods"] == {"train": ["2026-01", "2026-03"], "oot": ["2026-04", "2026-06"]}
    check_side(body["baseline"], v1, "RETAIL_APP", current, y, 0.95)
    check_side(body["version"], setup.v2, "RETAIL_APP", new, y, 0.95)
    check_delong(body, current, new, y, 0.95)
    # Income alone ranks worse than the three inputs, and this many rows tell them apart.
    assert body["delong"]["difference"] < 0 and body["verdict"] == "worse"

    # Another level widens every interval; the estimates stay.
    wide = run(setup.ana, setup.v2, level=0.99).json()
    assert wide["level"] == 0.99
    check_side(wide["baseline"], v1, "RETAIL_APP", current, y, 0.99)
    check_delong(wide, current, new, y, 0.99)
    assert wide["delong"]["lower"] < body["delong"]["lower"]
    assert wide["delong"]["difference"] == body["delong"]["difference"]

    # Turned around, the comparison flips its sign: v1 against v2 as the baseline.
    flipped = run(setup.ana, v1, against=setup.v2["id"]).json()
    assert flipped["baseline"]["id"] == setup.v2["id"] and flipped["version"]["id"] == v1["id"]
    assert flipped["delong"]["difference"] == pytest.approx(-body["delong"]["difference"], abs=1e-6)
    assert flipped["verdict"] == "better"
    assert flipped["periods"] == body["periods"]  # v1 was trained on the same dataset


def test_a_baseline_from_another_model(setup, db):
    got = run(setup.ana, setup.v1, against=setup.challenger["id"])
    assert got.status_code == 200, got.json()
    body = got.json()
    y, (current, new) = probabilities(db, setup.dataset, [setup.challenger, setup.v1])
    check_side(body["baseline"], setup.challenger, "CHALLENGER", current, y, 0.95)
    check_side(body["version"], setup.v1, "RETAIL_APP", new, y, 0.95)
    check_delong(body, current, new, y, 0.95)
    assert body["baseline"]["name"] == "挑战者" and body["version"]["name"] == "零售申请评分卡"

    # A dataset must carry the inputs of both versions.
    frame = loan_frame(rows=600).drop(columns=["年龄"])
    lacking = upload(setup.ana, csv(frame), name="no age").json()
    got = run(setup.ana, setup.v2, against=setup.challenger["id"], dataset_id=lacking["id"])
    assert got.status_code == 400 and got.json()["code"] == "missing_columns"
    assert got.json()["detail"] == {"columns": ["年龄"]}
    # v2 needs income alone, but v1 as its baseline needs age too.
    assert run(setup.ana, setup.v2, against=setup.v1["id"], dataset_id=lacking["id"]).json()["code"] == (
        "missing_columns"
    )


def test_month_filters(setup, db):
    got = run(setup.ana, setup.v2, against=setup.v1["id"], start="2026-04", end="2026-06")
    assert got.status_code == 200, got.json()
    body = got.json()
    y, (current, new) = probabilities(db, setup.dataset, [setup.v1, setup.v2], OOT)
    assert (body["start"], body["end"], body["rows"], body["bad"]) == (
        "2026-04",
        "2026-06",
        300,
        int(y.sum()),
    )
    assert len(y) == 300 and body["months"] == [f"2026-0{m}" for m in range(1, 7)]
    check_side(body["baseline"], setup.v1, "RETAIL_APP", current, y, 0.95)
    check_side(body["version"], setup.v2, "RETAIL_APP", new, y, 0.95)
    check_delong(body, current, new, y, 0.95)
    # The out-of-time AUC of v1 is the one its training reported, now with the same interval.
    oot = setup.v1["result"]["evaluation"]["oot"]["roc"]
    baseline = body["baseline"]
    assert (baseline["auc"], baseline["auc_lower"], baseline["auc_upper"]) == pytest.approx(
        (oot["auc"], oot["auc_lower"], oot["auc_upper"]), abs=2e-4
    )

    # Rows without an outcome are left out and counted; another dataset has no training periods.
    frame = loan_frame(rows=600)
    frame.loc[frame.index % 4 == 0, "target"] = np.nan
    partial = upload(setup.ana, csv(frame), name="partial").json()
    got = run(setup.ana, setup.v2, against=setup.v1["id"], dataset_id=partial["id"]).json()
    assert (got["rows"], got["unlabelled"], got["periods"]) == (450, 150, {})
    assert got["dataset"]["name"] == "partial"
    assert run(setup.ana, setup.v2, against=setup.v1["id"], start="2026-13").status_code == 422

    # A month range needs a date column, and DeLong two goods and two bads in it.
    frame = loan_frame(rows=600)
    feb = frame.apply_date.str.startswith("2026-02")
    frame.loc[feb, "target"] = 0
    frame.loc[frame.index[feb][0], "target"] = 1
    one_bad = upload(setup.ana, csv(frame), name="one bad in feb").json()
    feb_only = {"against": setup.v1["id"], "start": "2026-02", "end": "2026-02"}
    got = run(setup.ana, setup.v2, dataset_id=one_bad["id"], **feb_only)
    assert got.status_code == 400 and got.json()["code"] == "compare_labels"
    frame.loc[feb, "target"] = 0
    no_bad = upload(setup.ana, csv(frame), name="goods in feb").json()
    got = run(setup.ana, setup.v2, dataset_id=no_bad["id"], **feb_only)
    assert got.status_code == 400 and got.json()["code"] == "cutoff_labels"
    setup.ana.patch(f"{API}/datasets/{partial['id']}", json={"clear": ["date_column"]})
    got = run(setup.ana, setup.v2, against=setup.v1["id"], dataset_id=partial["id"], start="2026-01")
    assert got.status_code == 400 and got.json()["code"] == "no_date_column"


def test_the_default_baseline_and_errors(setup, db):
    ana, v1, v2 = setup.ana, setup.v1, setup.v2
    # No online version yet, then the online version itself: nothing to compare with by default.
    got = run(ana, v2)
    assert got.status_code == 400 and got.json()["code"] == "no_baseline"
    online(setup, v1)
    got = run(ana, v1)
    assert got.status_code == 400 and got.json()["code"] == "no_baseline"
    assert run(ana, v2).json()["baseline"]["id"] == v1["id"]
    # The online version of another model is not a default baseline.
    assert run(ana, setup.challenger).json()["code"] == "no_baseline"

    got = run(ana, v1, against=v1["id"])
    assert got.status_code == 400 and got.json()["code"] == "same_version"
    assert run(ana, {"id": MISSING}).json()["code"] == "version_not_found"
    assert run(ana, v2, against=MISSING).json()["code"] == "version_not_found"
    assert run(ana, v2, dataset_id=MISSING).json()["code"] == "dataset_not_found"
    for level in (0.5, 0.995, "high"):
        assert run(ana, v2, level=level).status_code == 422
    assert run(ana, v2, against="v1").status_code == 422

    # Versions still training have no scores, as baseline or as the version compared.
    body = {"dataset_id": setup.dataset["id"], "indicator_ids": list(setup.indicators.values()), "config": {}}
    pending = ana.post(f"{API}/models/{setup.model['id']}/versions", json=body).json()
    for got in (run(ana, v2, against=pending["id"]), run(ana, pending, against=v1["id"])):
        assert got.status_code == 409 and got.json()["code"] == "invalid_transition"

    # Read-only: comparing records nothing in the audit log.
    before = db.scalar(select(func.count()).select_from(AuditLog))
    assert run(ana, v2).status_code == 200
    assert run(setup.root, v2, against=setup.challenger["id"]).status_code == 200
    assert db.scalar(select(func.count()).select_from(AuditLog)) == before


def test_training_results_carry_the_auc_interval(setup, db):
    """Every split of a new version has kivi's 95% DeLong interval around its AUC."""
    evaluation = setup.v1["result"]["evaluation"]
    assert set(evaluation) == {"train", "test", "oot"}
    for split, entry in evaluation.items():
        r = entry["roc"]
        assert 0 < r["auc_se"] < 0.1, split
        assert r["auc_lower"] < r["auc"] < r["auc_upper"], split
        assert r["auc_upper"] - r["auc_lower"] == pytest.approx(2 * 1.959964 * r["auc_se"], abs=2e-4)
    # The out-of-time split is the last three months of the training dataset.
    y, (p,) = probabilities(db, setup.dataset, [setup.v1], OOT)
    assert len(y) == evaluation["oot"]["rows"]
    interval = roc_auc_interval(p, y).loc["auc"]
    oot = evaluation["oot"]["roc"]
    assert (oot["auc"], oot["auc_se"], oot["auc_lower"], oot["auc_upper"]) == pytest.approx(
        (interval.estimate, interval.se, interval.lower, interval.upper), abs=2e-4
    )


def test_roc_interval():
    rng = np.random.default_rng(7)
    y = pd.Series((rng.random(400) < 0.25).astype(int), index=np.arange(400) + 1000)
    risk = rng.random(400) + 0.4 * y.to_numpy()
    r = metrics.roc(y, risk)
    interval = roc_auc_interval(risk, y.to_numpy()).loc["auc"]
    assert (r["auc"], r["auc_se"], r["auc_lower"], r["auc_upper"]) == pytest.approx(
        (interval.estimate, interval.se, interval.lower, interval.upper), abs=1e-4
    )
    narrow = metrics.roc(y, risk, level=0.8)
    assert r["auc_lower"] < narrow["auc_lower"] < narrow["auc"] < narrow["auc_upper"] < r["auc_upper"]
    # kivi needs two events and two non-events; with fewer the AUC has no interval.
    one = metrics.roc(pd.Series([0, 0, 0, 1, 0]), np.array([0.1, 0.2, 0.3, 0.4, 0.5]))
    assert one["auc"] == 0.75 and (one["auc_se"], one["auc_lower"], one["auc_upper"]) == (None, None, None)
