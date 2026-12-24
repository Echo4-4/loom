"""Features: the merge warning for failing checks, and PR reviews."""
import pytest

import loom

HEAD = "e" * 40


def pr(n=5, **kw):
    return {"number": n, "title": "Add login", "head": {"ref": "login", "sha": HEAD, "repo": {"full_name": "acme/app"}},
            "base": {"ref": "main", "repo": {"full_name": "acme/app"}}, "user": {"login": "dev"}, "draft": False,
            "html_url": f"https://github.com/acme/app/pull/{n}", "mergeable": True, "state": "open", **kw}


def checks(fake_gh, *runs, statuses=()):
    fake_gh.on("GET", rf"/repos/acme/app/commits/{HEAD}/check-runs", {"check_runs": [
        {"name": n, "status": s, "conclusion": c, "html_url": ""} for n, s, c in runs]})
    fake_gh.on("GET", rf"/repos/acme/app/commits/{HEAD}/status", {"statuses": list(statuses)})


@pytest.fixture
def merging(fake_gh):
    fake_gh.on("GET", r"/repos/acme/app/pulls/5", pr())
    fake_gh.on("PUT", r"/repos/acme/app/pulls/5/merge", {"merged": True, "sha": "f" * 40})
    return fake_gh


def merge(client, repo, **kw):
    return client.post("/api/gh/pr_merge", json={"path": str(repo), "token": "t", "number": 5, **kw})


def test_merge_is_stopped_when_checks_failed(client, repo, merging):
    checks(merging, ("tests", "completed", "failure"), ("lint", "completed", "success"))
    r = merge(client, repo)
    assert r.status_code == 400 and r.json()["detail"] == "CHECKS_FAILED: tests"
    assert not merging.sent("PUT", r"/repos/acme/app/pulls/5/merge")


def test_merge_waits_for_running_checks(client, repo, merging):
    checks(merging, ("tests", "in_progress", None))
    assert merge(client, repo).json()["detail"].startswith("CHECKS_PENDING")


def test_merge_anyway_after_the_warning(client, repo, merging):
    checks(merging, ("tests", "completed", "failure"))
    assert merge(client, repo, allow_failing=True).json()["merged"] is True


def test_green_checks_merge_without_a_prompt(client, repo, merging):
    checks(merging, ("tests", "completed", "success"))
    assert merge(client, repo).json()["merged"] is True


def test_no_checks_at_all_merges(client, repo, merging):
    checks(merging)
    assert merge(client, repo).json()["merged"] is True


def test_pr_detail(client, repo, fake_gh):
    fake_gh.on("GET", r"/repos/acme/app/pulls/5", pr(body="Fixes login"))
    fake_gh.on("GET", r"/repos/acme/app/pulls/5/files", [{"filename": "app.py", "status": "modified", "additions": 2,
                                                          "deletions": 1, "patch": "@@ -1,2 +1,3 @@\n a\n-b\n+c\n+d"}])
    fake_gh.on("GET", r"/repos/acme/app/pulls/5/reviews", [
        {"user": {"login": "ann"}, "state": "CHANGES_REQUESTED", "body": "no", "submitted_at": "2026-12-01T01:00:00Z"},
        {"user": {"login": "ann"}, "state": "APPROVED", "body": "ok now", "submitted_at": "2026-12-02T01:00:00Z"},
        {"user": {"login": "bob"}, "state": "COMMENTED", "body": "hm", "submitted_at": "2026-12-02T02:00:00Z"}])
    fake_gh.on("GET", r"/repos/acme/app/issues/5/comments", [{"user": {"login": "dev"}, "body": "ping", "created_at": "2026-12-03T00:00:00Z"}])
    fake_gh.on("GET", r"/repos/acme/app/pulls/5/comments", [{"user": {"login": "bob"}, "body": "nit", "path": "app.py", "line": 2,
                                                             "created_at": "2026-12-01T05:00:00Z"}])
    checks(fake_gh, ("tests", "completed", "success"))
    j = client.post("/api/gh/pr_detail", json={"path": str(repo), "number": 5}).json()
    assert j["body"] == "Fixes login" and j["files"][0]["file"] == "app.py" and j["checks"]["state"] == "success"
    assert j["verdicts"] == {"ann": "APPROVED"}
    assert [c["body"] for c in j["comments"]] == ["nit", "ping"] and j["comments"][0]["line"] == 2


def review(client, repo, **kw):
    return client.post("/api/gh/pr_review", json={"path": str(repo), "token": "t", "number": 5, **kw})


def test_approve_with_line_comments(client, repo, fake_gh):
    fake_gh.on("GET", r"/repos/acme/app/pulls/5", pr())
    fake_gh.on("POST", r"/repos/acme/app/pulls/5/reviews", {"state": "APPROVED", "html_url": "u"})
    r = review(client, repo, event="APPROVE", comments=[{"path": "app.py", "line": 3, "side": "RIGHT", "body": "nice"},
                                                         {"path": "app.py", "line": 1, "side": "LEFT", "body": "gone"},
                                                         {"path": "app.py", "line": 2, "body": " "}])
    assert r.json() == {"state": "APPROVED", "url": "u", "comments": 2}
    sent = fake_gh.calls[-1]["body"]
    assert sent["event"] == "APPROVE" and sent["commit_id"] == HEAD and "body" not in sent
    assert sent["comments"][1] == {"path": "app.py", "line": 1, "side": "LEFT", "body": "gone"}


def test_request_changes_needs_a_reason(client, repo, fake_gh):
    assert review(client, repo, event="REQUEST_CHANGES").status_code == 400
    assert review(client, repo, event="COMMENT").status_code == 400
    assert review(client, repo, event="MERGE", body="x").status_code == 400
    assert review(client, repo, event="APPROVE", token="").status_code == 400


def test_plain_comment(client, repo, fake_gh):
    fake_gh.on("POST", r"/repos/acme/app/issues/5/comments", {"html_url": "c"})
    assert client.post("/api/gh/comment", json={"path": str(repo), "token": "t", "number": 5, "body": "LGTM"}).json() == {"url": "c"}
