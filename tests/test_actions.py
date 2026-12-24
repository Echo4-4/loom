"""Features: CI badges, runs list, job logs that jump to the error, re-run / cancel / start, approvals."""
import pytest

import loom

SHA_A, SHA_B, SHA_C = "a" * 40, "b" * 40, "c" * 40


def wf_run(id, sha, wf, num, status="completed", conclusion="success", **kw):
    return {"id": id, "head_sha": sha, "workflow_id": wf, "run_number": num, "status": status, "conclusion": conclusion,
            "name": f"wf{wf}", "html_url": f"https://github.com/acme/app/actions/runs/{id}", "head_branch": "main",
            "event": "push", "display_title": "msg", "created_at": "2026-12-01T10:00:00Z", **kw}


@pytest.mark.parametrize("items,state", [
    ([], "none"),
    ([{"status": "completed", "conclusion": "success"}, {"status": "completed", "conclusion": "skipped"}], "success"),
    ([{"status": "completed", "conclusion": "success"}, {"status": "in_progress", "conclusion": None}], "pending"),
    ([{"status": "in_progress", "conclusion": None}, {"status": "completed", "conclusion": "failure"}], "failure"),
    ([{"status": "completed", "conclusion": "timed_out"}], "failure"),
    ([{"status": "waiting", "conclusion": None}], "pending"),
])
def test_badge_state(items, state):
    assert loom.check_state(items) == state


def test_badges_use_the_latest_run_of_each_workflow(repo, client, fake_gh):
    fake_gh.on("GET", r"/repos/acme/app/actions/runs", {"workflow_runs": [
        wf_run(1, SHA_A, 10, 1, conclusion="failure"),
        wf_run(2, SHA_A, 10, 2, conclusion="success"),          # re-run fixed it
        wf_run(3, SHA_A, 11, 5, status="in_progress", conclusion=None),
        wf_run(4, SHA_B, 10, 3, conclusion="failure"),
        wf_run(5, "d" * 40, 10, 4)]})
    j = client.post("/api/gh/checks", json={"path": str(repo), "shas": [SHA_A, SHA_B, SHA_C, "nope"]}).json()
    assert j["checks"][SHA_A]["state"] == "pending" and j["checks"][SHA_A]["total"] == 2
    assert j["checks"][SHA_B]["state"] == "failure"
    assert SHA_C not in j["checks"] and len(fake_gh.calls) == 1        # one GitHub call for every badge


def test_commit_checks_combines_check_runs_and_statuses(repo, client, fake_gh):
    fake_gh.on("GET", rf"/repos/acme/app/commits/{SHA_A}/check-runs", {"check_runs": [
        {"name": "test", "status": "completed", "conclusion": "success", "html_url": "u"}]})
    fake_gh.on("GET", rf"/repos/acme/app/commits/{SHA_A}/status", {"statuses": [
        {"context": "ci/jenkins", "state": "failure", "target_url": "j"}]})
    j = client.post("/api/gh/commit_checks", json={"path": str(repo), "sha": SHA_A}).json()
    assert j["state"] == "failure" and j["passed"] == 1 and j["failed"] == 1
    assert {i["name"] for i in j["items"]} == {"test", "ci/jenkins"}


def test_unpushed_commit_has_no_checks(repo, client, fake_gh):
    fake_gh.on("GET", r"/repos/acme/app/commits/\w+/check-runs", loom.HTTPException(400, "GitHub couldn't process it - No commit found"))
    assert client.post("/api/gh/commit_checks", json={"path": str(repo), "sha": SHA_A}).json()["state"] == "none"


def test_runs_list_includes_workflows_not_pushed_yet(repo, client, fake_gh):
    repo.write(".github/workflows/tests.yml", "on:\n  workflow_dispatch:\n")
    repo.write(".github/workflows/new.yml", "on: push\n")
    fake_gh.on("GET", r"/repos/acme/app/actions/runs", {"workflow_runs": [wf_run(7, SHA_A, 10, 9)]})
    fake_gh.on("GET", r"/repos/acme/app/actions/workflows", {"workflows": [
        {"id": 10, "name": "Tests", "path": ".github/workflows/tests.yml", "state": "active"}]})
    j = client.post("/api/gh/runs", json={"path": str(repo)}).json()
    assert j["runs"][0]["id"] == 7 and j["runs"][0]["conclusion"] == "success"
    wf = {w["path"]: w for w in j["workflows"]}
    assert wf[".github/workflows/tests.yml"]["dispatch"] is True
    assert wf[".github/workflows/new.yml"]["state"] == "not_pushed" and wf[".github/workflows/new.yml"]["dispatch"] is False


def test_runs_filters_are_passed_to_github(repo, client, fake_gh):
    fake_gh.on("GET", r"/repos/acme/app/actions/workflows/10/runs", {"workflow_runs": []})
    fake_gh.on("GET", r"/repos/acme/app/actions/workflows", {"workflows": []})
    client.post("/api/gh/runs", json={"path": str(repo), "workflow": 10, "branch": "feat/x", "status": "failure"})
    call = fake_gh.sent("GET", r"/repos/acme/app/actions/workflows/10/runs")[0]["path"]
    assert "branch=feat%2Fx" in call and "status=failure" in call


def test_run_jobs_with_a_deployment_waiting(repo, client, fake_gh):
    fake_gh.on("GET", r"/repos/acme/app/actions/runs/7", wf_run(7, SHA_A, 10, 9, status="waiting", conclusion=None))
    fake_gh.on("GET", r"/repos/acme/app/actions/runs/7/jobs", {"jobs": [
        {"id": 70, "name": "plan", "status": "completed", "conclusion": "success", "steps": [
            {"number": 1, "name": "init", "status": "completed", "conclusion": "success"}]}]})
    fake_gh.on("GET", r"/repos/acme/app/actions/runs/7/pending_deployments", [
        {"environment": {"id": 99, "name": "production"}, "current_user_can_approve": True, "wait_timer": 0,
         "reviewers": [{"type": "User", "reviewer": {"login": "boss"}}]}])
    j = client.post("/api/gh/run_jobs", json={"path": str(repo), "run_id": 7}).json()
    assert j["jobs"][0]["steps"][0]["name"] == "init"
    assert j["pending"] == [{"env_id": 99, "env": "production", "can_approve": True, "wait_timer": 0, "reviewers": ["boss"]}]


def test_approve_and_reject_deployments(repo, client, fake_gh):
    fake_gh.on("POST", r"/repos/acme/app/actions/runs/7/pending_deployments", [])
    body = {"path": str(repo), "token": "t", "run_id": 7, "env_ids": [99], "state": "approved"}
    assert client.post("/api/gh/deployment_review", json=body).status_code == 200
    assert fake_gh.calls[-1]["body"] == {"environment_ids": [99], "state": "approved", "comment": "Approved in Loom"}
    assert client.post("/api/gh/deployment_review", json={**body, "state": "maybe"}).status_code == 400
    assert client.post("/api/gh/deployment_review", json={**body, "token": ""}).status_code == 400


@pytest.mark.parametrize("action,tail", [("rerun", "rerun"), ("rerun_failed", "rerun-failed-jobs"), ("cancel", "cancel")])
def test_rerun_and_cancel(repo, client, fake_gh, action, tail):
    fake_gh.on("POST", rf"/repos/acme/app/actions/runs/7/{tail}", {})
    r = client.post("/api/gh/run_action", json={"path": str(repo), "token": "t", "run_id": 7, "action": action})
    assert r.status_code == 200 and fake_gh.sent("POST", rf"/repos/acme/app/actions/runs/7/{tail}")


def test_run_action_needs_token_and_known_action(repo, client, fake_gh):
    assert client.post("/api/gh/run_action", json={"path": str(repo), "run_id": 7, "action": "rerun"}).status_code == 400
    assert client.post("/api/gh/run_action", json={"path": str(repo), "token": "t", "run_id": 7, "action": "delete"}).status_code == 400


def test_start_a_workflow_with_inputs(repo, client, fake_gh):
    fake_gh.on("POST", r"/repos/acme/app/actions/workflows/deploy\.yml/dispatches", {})
    r = client.post("/api/gh/dispatch", json={"path": str(repo), "token": "t", "workflow": ".github/workflows/deploy.yml",
                                             "ref": "main", "inputs": {"env": "staging", "dry_run": True}})
    assert r.status_code == 200
    assert fake_gh.calls[-1]["body"] == {"ref": "main", "inputs": {"env": "staging", "dry_run": "True"}}
    bad = client.post("/api/gh/dispatch", json={"path": str(repo), "token": "t", "workflow": "../x", "ref": "main"})
    assert bad.status_code == 400


WORKFLOW = """name: Deploy
on:
  push:
    branches: [main]
  workflow_dispatch:
    inputs:
      environment:
        description: 'Where to deploy'
        required: true
        type: choice
        options:
          - staging
          - production
      dry_run:
        description: Only plan
        type: boolean
        default: true
      version:
        description: "Image tag"
        options: [a, b]
jobs:
  x:
    runs-on: ubuntu-latest
"""


def test_reads_workflow_dispatch_inputs():
    ins = {i["name"]: i for i in loom.dispatch_inputs(WORKFLOW)}
    assert list(ins) == ["environment", "dry_run", "version"]
    assert ins["environment"]["options"] == ["staging", "production"] and ins["environment"]["required"]
    assert ins["dry_run"]["type"] == "boolean" and ins["dry_run"]["default"] == "true"
    assert ins["version"]["options"] == ["a", "b"] and ins["version"]["description"] == "Image tag"
    assert loom.dispatch_inputs("on:\n  workflow_dispatch:\njobs: {}\n") == []
    assert loom.dispatch_inputs("on: push\n") == []


def test_workflow_inputs_endpoint_reads_the_local_file(repo, client):
    repo.write(".github/workflows/deploy.yml", WORKFLOW)
    j = client.post("/api/gh/workflow_inputs", json={"path": str(repo), "workflow_path": ".github/workflows/deploy.yml"}).json()
    assert j["dispatch"] and len(j["inputs"]) == 3
    assert client.post("/api/gh/workflow_inputs", json={"path": str(repo), "workflow_path": "../etc/passwd"}).status_code == 400


LOG = """2026-12-01T10:00:00.0000000Z ##[group]Run actions/checkout@v4
2026-12-01T10:00:01.0000000Z Syncing repository
2026-12-01T10:00:02.0000000Z ##[endgroup]
2026-12-01T10:00:03.0000000Z ##[group]Run python -m pytest -q
2026-12-01T10:00:04.0000000Z \x1b[32m....\x1b[0m
2026-12-01T10:00:05.0000000Z FAILED tests/test_app.py::test_login - AssertionError: 401 != 200
2026-12-01T10:00:06.0000000Z 1 failed, 4 passed in 0.12s
2026-12-01T10:00:07.0000000Z ##[error]Process completed with exit code 1.
"""


def test_log_jumps_to_the_real_error():
    j = loom.parse_log(LOG)
    assert j["lines"][j["target"]].startswith("FAILED tests/test_app.py::test_login")
    assert j["lines"][j["errors"][0]] == "✗ Process completed with exit code 1."
    assert [g["title"] for g in j["groups"]] == ["Run actions/checkout@v4", "Run python -m pytest -q"]
    assert all("\x1b" not in l and not l.startswith("2026-") for l in j["lines"])


def test_log_without_error_markers():
    j = loom.parse_log("2026-12-01T10:00:00Z all good\n2026-12-01T10:00:01Z done\n")
    assert j["target"] is None and j["errors"] == []


def test_job_log_endpoint(repo, client, fake_gh):
    fake_gh.on("GET", r"/repos/acme/app/actions/jobs/70/logs", LOG)
    assert client.post("/api/gh/job_log", json={"path": str(repo), "job_id": 70}).status_code == 400   # needs a token
    j = client.post("/api/gh/job_log", json={"path": str(repo), "token": "t", "job_id": 70}).json()
    assert "test_login" in j["lines"][j["target"]]


def test_log_redirect_never_forwards_the_token():
    import urllib.request
    h = loom._DropAuthOnRedirect()
    req = urllib.request.Request("https://api.github.com/repos/a/b/actions/jobs/1/logs", headers={"Authorization": "Bearer t"})
    new = h.redirect_request(req, None, 302, "Found", {}, "https://pipelines.blob.core.windows.net/logs?sig=x")
    assert not new.has_header("Authorization")
    same = h.redirect_request(req, None, 302, "Found", {}, "https://api.github.com/other")
    assert same.has_header("Authorization")


def test_not_a_github_origin(repo, client):
    repo.git("remote", "set-url", "origin", "https://gitlab.com/acme/app.git")
    r = client.post("/api/gh/runs", json={"path": str(repo)})
    assert r.status_code == 400 and "not a GitHub repo" in r.json()["detail"]
