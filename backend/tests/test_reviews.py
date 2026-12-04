"""The reviewers' inbox (/reviews) and training progress reporting."""

import re
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from conftest import loan_csv, loan_frame, upload
from sqlalchemy import event, func, text, update

from kivi_ui import jobs
from kivi_ui.analytics.training import Candidate, TrainConfig, train
from kivi_ui.config import get_settings
from kivi_ui.db import get_engine
from kivi_ui.models import Job, Role

API = "/api/v1"


@pytest.fixture
def users(make_user, login):
    """An analyst author and two administrators."""
    make_user("ana")
    make_user("root", Role.admin)
    make_user("rex", Role.admin)
    return SimpleNamespace(ana=login("ana"), root=login("root"), rex=login("rex"))


def trained_version(c, columns=("income", "city", "年龄")) -> dict:
    dataset = upload(c, loan_csv(rows=600)).json()
    body = {"dataset_id": dataset["id"], "columns": list(columns)}
    indicators = c.post(f"{API}/indicators/import", json=body)
    assert indicators.status_code == 201, indicators.json()
    model = c.post(f"{API}/models", json={"code": "retail_app", "name": "零售申请评分卡"}).json()
    body = {"dataset_id": dataset["id"], "indicator_ids": [i["id"] for i in indicators.json()], "config": {}}
    version = c.post(f"{API}/models/{model['id']}/versions", json=body)
    assert version.status_code == 201, version.json()
    assert jobs.run_pending() == 1
    return c.get(f"{API}/model-versions/{version.json()['id']}").json()


def strategy_draft(c) -> dict:
    strategy = c.post(f"{API}/strategies", json={"code": "retail_apply", "name": "零售准入策略"}).json()
    draft = strategy["versions"][0]
    rule = {
        "code": "R01",
        "name": "too young",
        "decision": "reject",
        "when": {"mode": "all", "items": [{"field": "age", "op": "lt", "value": 18}]},
    }
    saved = c.put(
        f"{API}/strategy-versions/{draft['id']}",
        json={"definition": {"default_decision": "pass", "rules": [rule]}},
    )
    assert saved.status_code == 200, saved.json()
    return draft


def reviews(c) -> list[dict]:
    response = c.get(f"{API}/reviews")
    assert response.status_code == 200, response.json()
    return response.json()


def test_reviews_list_versions_waiting_for_approval(users):
    assert reviews(users.root) == []
    model_version = trained_version(users.ana)
    draft = strategy_draft(users.ana)
    # Drafts are not in review yet.
    assert reviews(users.root) == []

    submit = users.ana.post(f"{API}/model-versions/{model_version['id']}/submit", json={"comment": ""})
    assert submit.status_code == 200, submit.json()
    submit = users.ana.post(f"{API}/strategy-versions/{draft['id']}/submit", json={"comment": ""})
    assert submit.status_code == 200, submit.json()

    items = reviews(users.root)
    assert [(i["kind"], i["code"], i["version"]) for i in items] == [
        ("model", "RETAIL_APP", 1),
        ("strategy", "RETAIL_APPLY", 1),
    ]
    assert items[0]["id"] == model_version["id"] and items[0]["parent_id"] == model_version["model"]["id"]
    assert items[0]["submitter"]["username"] == "ana" and items[0]["submitted_at"] is not None
    assert items[1]["name"] == "零售准入策略"

    # Only administrators approve, so only they have an inbox.
    assert users.ana.get(f"{API}/reviews").status_code == 403

    # An approved version leaves the inbox.
    approve = users.root.post(f"{API}/model-versions/{model_version['id']}/approve", json={"comment": ""})
    assert approve.status_code == 200, approve.json()
    assert [i["kind"] for i in reviews(users.root)] == ["strategy"]


def test_four_eyes_keeps_own_submissions_out_of_the_inbox(users, monkeypatch):
    version = trained_version(users.root)
    submit = users.root.post(f"{API}/model-versions/{version['id']}/submit", json={"comment": ""})
    assert submit.status_code == 200, submit.json()
    # root wrote and submitted it, so it waits for rex.
    assert reviews(users.root) == []
    assert [i["id"] for i in reviews(users.rex)] == [version["id"]]

    monkeypatch.setenv("KIVI_REQUIRE_FOUR_EYES", "false")
    get_settings.cache_clear()
    assert [i["id"] for i in reviews(users.root)] == [version["id"]]


@contextmanager
def statements():
    """The SQL statements run while the block runs."""
    seen: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_the_inbox_reads_versions_in_one_light_query_per_kind(users):
    """The bell polls /reviews every minute: no version's result or definition, no query per item."""
    model_version = trained_version(users.ana)
    assert (
        users.ana.post(f"{API}/model-versions/{model_version['id']}/submit", json={"comment": ""}).status_code
        == 200
    )
    for n in range(4):
        strategy = users.ana.post(f"{API}/strategies", json={"code": f"s{n}", "name": f"策略 {n}"}).json()
        draft = strategy["versions"][0]
        rule = {
            "code": "R01",
            "name": "r",
            "when": {"mode": "all", "items": [{"field": "age", "op": "lt", "value": 18}]},
        }
        users.ana.put(f"{API}/strategy-versions/{draft['id']}", json={"definition": {"rules": [rule]}})
        assert (
            users.ana.post(f"{API}/strategy-versions/{draft['id']}/submit", json={"comment": ""}).status_code
            == 200
        )

    with statements() as seen:
        items = reviews(users.root)
    assert [i["kind"] for i in items] == ["model", "strategy", "strategy", "strategy", "strategy"]
    assert {i["submitter"]["username"] for i in items} == {"ana"}
    versions = [s for s in seen if re.search(r"\b(model|strategy)_versions\b", s)]
    assert len(versions) == 2, versions
    heavy = re.compile(r"_versions\.(result|config|definition|backtest)\b")
    assert not [s for s in versions if heavy.search(s)]
    # The model or strategy of each version is joined, not loaded one by one.
    assert not [s for s in seen if re.search(r"\bFROM (risk_models|strategies)\b", s)]


def test_training_reports_progress_at_each_step():
    frame = loan_frame(rows=600)
    y = frame["target"]
    spec = {"method": "quantile", "bins": 5}
    candidates = [
        Candidate("1", "income", "收入", None, "income", "numeric", None, spec, None),
        Candidate("2", "age", "年龄", None, "年龄", "numeric", None, spec, None),
    ]
    shares: list[float] = []
    train(frame, y, frame["apply_date"], candidates, TrainConfig(oot_months=1), progress=shares.append)
    assert shares == [0.6, 0.7, 0.8, 0.88, 0.92, 0.96]


def test_report_progress_is_visible_before_the_job_ends(db):
    job = Job(kind="train_model", params={})
    db.add(job)
    db.commit()
    jobs.report_progress(job.id, 0.42)
    db.expire_all()
    assert db.get(Job, job.id).progress == pytest.approx(0.42)
    jobs.report_progress(job.id, 7)
    db.expire_all()
    assert db.get(Job, job.id).progress == 1


def test_any_viewer_follows_training_progress_on_the_version(users, make_user, login):
    make_user("bob")
    bob = login("bob")
    dataset = upload(users.ana, loan_csv(rows=600)).json()
    body = {"dataset_id": dataset["id"], "columns": ["income", "city"]}
    indicators = users.ana.post(f"{API}/indicators/import", json=body).json()
    model = users.ana.post(f"{API}/models", json={"code": "retail_app", "name": "零售申请评分卡"}).json()
    body = {"dataset_id": dataset["id"], "indicator_ids": [i["id"] for i in indicators], "config": {}}
    version = users.ana.post(f"{API}/models/{model['id']}/versions", json=body).json()

    # bob did not start the job, so /jobs/{id} is not his to read; the version carries its state.
    assert bob.get(f"{API}/jobs/{version['job_id']}").status_code == 404
    detail = bob.get(f"{API}/model-versions/{version['id']}").json()
    assert detail["training"] == {"status": "queued", "progress": 0.0}
    jobs.report_progress(version["job_id"], 0.6)
    training = bob.get(f"{API}/model-versions/{version['id']}").json()["training"]
    assert training["progress"] == pytest.approx(0.6)

    assert jobs.run_pending() == 1
    done = bob.get(f"{API}/model-versions/{version['id']}").json()
    assert done["status"] == "draft" and done["training"] is None


def test_a_failed_progress_write_does_not_fail_the_job(monkeypatch):
    def broken():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(jobs, "get_sessionmaker", broken)
    jobs.report_progress(uuid.uuid4(), 0.5)  # logged, not raised


def test_a_requeued_job_starts_its_progress_again(db):
    job = Job(kind="no_such_kind", params={}, status="running", progress=0.7)
    db.add(job)
    db.commit()
    db.execute(update(Job).where(Job.id == job.id).values(started_at=func.now() - text("interval '2 hours'")))
    db.commit()
    jobs.requeue_stale(minutes=30)
    db.expire_all()
    assert (db.get(Job, job.id).status, db.get(Job, job.id).progress) == ("queued", 0)
