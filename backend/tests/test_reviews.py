"""The reviewers' inbox (/reviews) and training progress reporting."""

from types import SimpleNamespace

import pytest
from conftest import loan_csv, loan_frame, upload

from kivi_ui import jobs
from kivi_ui.analytics.training import Candidate, TrainConfig, train
from kivi_ui.config import get_settings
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
