"""Features: issues (view, create, branch from one) and releases."""


def issue(n, title="Login fails", **kw):
    return {"number": n, "title": title, "state": "open", "user": {"login": "dev"}, "labels": [{"name": "bug", "color": "d73a4a"}],
            "assignees": [], "comments": 0, "html_url": f"https://github.com/acme/app/issues/{n}", **kw}


def test_issue_list_leaves_out_pull_requests(client, repo, fake_gh):
    fake_gh.on("GET", r"/repos/acme/app/issues", [issue(1), issue(2, pull_request={"url": "x"})])
    fake_gh.on("GET", r"/repos/acme/app/labels", [{"name": "bug"}, {"name": "infra"}])
    j = client.post("/api/gh/issues", json={"path": str(repo), "state": "all", "label": "bug"}).json()
    assert [i["number"] for i in j["issues"]] == [1] and j["labels"] == ["bug", "infra"]
    q = fake_gh.sent("GET", r"/repos/acme/app/issues")[0]["path"]
    assert "state=all" in q and "labels=bug" in q


def test_create_close_and_reopen(client, repo, fake_gh):
    fake_gh.on("POST", r"/repos/acme/app/issues", lambda p, b: issue(9, b["title"]))
    fake_gh.on("PATCH", r"/repos/acme/app/issues/9", lambda p, b: issue(9, state=b["state"]))
    base = {"path": str(repo), "token": "t"}
    assert client.post("/api/gh/issue_create", json={**base, "title": "Disk full", "labels": ["infra"]}).json()["title"] == "Disk full"
    assert fake_gh.calls[-1]["body"] == {"title": "Disk full", "body": "", "labels": ["infra"]}
    assert client.post("/api/gh/issue_state", json={**base, "number": 9, "state": "closed", "reason": "not_planned"}).json()["state"] == "closed"
    assert fake_gh.calls[-1]["body"] == {"state": "closed", "state_reason": "not_planned"}
    assert client.post("/api/gh/issue_create", json={"path": str(repo), "title": "x"}).status_code == 400   # no token


def test_branch_from_an_issue_starts_at_origins_default(client, repo):
    main = repo.git("rev-parse", "HEAD")
    repo.git("update-ref", "refs/remotes/origin/main", main)
    repo.git("switch", "-q", "-c", "elsewhere")
    repo.commit("x.txt", "unrelated\n")
    j = client.post("/api/issue_branch", json={"path": str(repo), "number": 42, "title": "Login fails on Safari!!"}).json()
    assert j["exit_code"] == 0 and j["branch"] == "issue-42-login-fails-on-safari"
    assert repo.git("rev-parse", "HEAD") == main
    assert repo.git("config", "--get", "branch.issue-42-login-fails-on-safari.merge", check=False) == ""   # not tracking main
    j = client.post("/api/issue_branch", json={"path": str(repo), "number": 42, "title": "Login fails on Safari!!"}).json()
    assert j["existed"] and j["exit_code"] == 0


def test_releases_list_and_create(client, repo, fake_gh):
    fake_gh.on("GET", r"/repos/acme/app/releases", [{"id": 1, "tag_name": "v1.0.0", "name": "", "html_url": "u", "draft": False,
                                                     "prerelease": False, "author": {"login": "dev"},
                                                     "assets": [{"name": "app.tgz", "browser_download_url": "d", "size": 5}]}])
    fake_gh.on("POST", r"/repos/acme/app/releases", {"id": 2, "html_url": "u2", "tag_name": "v1.1.0"})
    rel = client.post("/api/gh/releases", json={"path": str(repo)}).json()["releases"][0]
    assert rel["name"] == "v1.0.0" and rel["assets"][0]["name"] == "app.tgz"
    r = client.post("/api/gh/release_create", json={"path": str(repo), "token": "t", "tag": "v1.1.0", "target": "main",
                                                    "generate_notes": True})
    assert r.json()["id"] == 2
    assert fake_gh.calls[-1]["body"] == {"tag_name": "v1.1.0", "name": "v1.1.0", "body": "", "draft": False,
                                         "prerelease": False, "generate_release_notes": True, "target_commitish": "main"}
    assert client.post("/api/gh/release_create", json={"path": str(repo), "token": "t", "tag": "bad tag"}).status_code == 400


def test_release_notes_preview(client, repo, fake_gh):
    fake_gh.on("POST", r"/repos/acme/app/releases/generate-notes", {"name": "v2", "body": "## What's changed"})
    j = client.post("/api/gh/release_notes", json={"path": str(repo), "tag": "v2.0.0", "previous": "v1.0.0"}).json()
    assert j["body"].startswith("## What") and fake_gh.calls[-1]["body"]["previous_tag_name"] == "v1.0.0"
