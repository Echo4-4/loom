"""Features: clone, amend, revert, cherry-pick buttons; the stash list; tags."""
import pytest

import loom


def test_amend_message_only(repo, run):
    repo.commit("a.txt", "1\n", "tpyo")
    assert run("amend", message="typo fixed")["exit_code"] == 0
    assert repo.git("log", "-1", "--format=%s") == "typo fixed"
    assert repo.git("rev-list", "--count", "HEAD") == "2"


def test_amend_adds_staged_changes_and_keeps_message(repo, run):
    repo.commit("a.txt", "1\n", "add a")
    repo.write("b.txt", "forgot me\n")
    repo.git("add", "b.txt")
    assert run("amend")["exit_code"] == 0
    assert repo.git("log", "-1", "--format=%s") == "add a"
    assert "b.txt" in repo.git("show", "--name-only", "--format=", "HEAD")


def test_revert(repo, run):
    h = repo.commit("a.txt", "bad\n", "bad change")
    assert run("revert", hash=h)["exit_code"] == 0
    assert not (repo.path / "a.txt").exists()
    assert repo.git("log", "-1", "--format=%s").startswith('Revert "bad change"')


def test_cherry_pick_from_another_branch(repo, run):
    repo.git("switch", "-q", "-c", "feature")
    h = repo.commit("f.txt", "feature\n", "the fix")
    repo.git("switch", "-q", "main")
    assert run("cherry_pick", hash=h)["exit_code"] == 0
    assert (repo.path / "f.txt").read_text() == "feature\n"


def test_cherry_pick_conflict_is_explained(repo, run):
    repo.commit("c.txt", "base\n")
    repo.git("switch", "-q", "-c", "other")
    h = repo.commit("c.txt", "theirs\n")
    repo.git("switch", "-q", "main")
    repo.commit("c.txt", "ours\n")
    r = run("cherry_pick", hash=h)
    assert r["exit_code"] and r["hint"]["title"] == "There are conflicts to resolve"


def test_branch_at_and_undo_last_commit(repo, run):
    first = repo.git("rev-parse", "HEAD")
    repo.commit("x.txt", "x\n")
    assert run("branch_at", branch="rescue", hash=first[:8])["exit_code"] == 0
    assert repo.git("rev-parse", "rescue") == first
    assert run("reset_soft")["exit_code"] == 0
    assert repo.git("diff", "--cached", "--name-only") == "x.txt"


def test_stash_list_show_apply_drop(repo, run):
    repo.commit("s.txt", "one\n")
    repo.write("s.txt", "two\n")
    repo.write("new.txt", "untracked\n")
    assert run("stash_push", message="wip: two", untracked=True)["exit_code"] == 0
    repo.write("s.txt", "three\n")
    assert run("stash_push", message="wip: three")["exit_code"] == 0
    lst = run("stash_list")["stdout"].strip().split("\n")
    assert [x.split("\x1f")[0] for x in lst] == ["stash@{0}", "stash@{1}"]
    assert "wip: three" in lst[0] and "wip: two" in lst[1]
    show = run("stash_show", ref="stash@{1}")["stdout"]
    assert "+two" in show and "new.txt" in show
    assert run("stash_apply", ref="stash@{1}")["exit_code"] == 0
    assert (repo.path / "s.txt").read_text() == "two\n"
    repo.git("checkout", "--", "s.txt")
    (repo.path / "new.txt").unlink()
    assert run("stash_drop", ref="stash@{0}")["exit_code"] == 0
    assert len(run("stash_list")["stdout"].strip().split("\n")) == 1


def test_stash_to_branch(repo, run):
    repo.commit("s.txt", "one\n")
    repo.write("s.txt", "changed\n")
    run("stash_push", message="idea")
    assert run("stash_branch", branch="idea", ref="stash@{0}")["exit_code"] == 0
    assert repo.git("branch", "--show-current") == "idea"
    assert (repo.path / "s.txt").read_text() == "changed\n"


def test_tags_create_list_delete(repo, run, client):
    first = repo.git("rev-parse", "HEAD")
    repo.commit("a.txt", "a\n")
    assert run("tag_create", tag="v1.0.0", message="First release", hash=first)["exit_code"] == 0
    assert run("tag_create", tag="nightly")["exit_code"] == 0
    j = client.post("/api/tags", json={"path": str(repo)}).json()
    by = {t["name"]: t for t in j["tags"]}
    assert by["v1.0.0"]["annotated"] and by["v1.0.0"]["commit"] == first and by["v1.0.0"]["message"] == "First release"
    assert not by["nightly"]["annotated"] and by["nightly"]["commit"] == repo.git("rev-parse", "HEAD")
    assert run("tag_delete", tag="nightly")["exit_code"] == 0
    assert [t["name"] for t in client.post("/api/tags", json={"path": str(repo)}).json()["tags"]] == ["v1.0.0"]


def test_latest_tag_and_commits_since(repo, run, client):
    run("tag_create", tag="v0.1.0", message="r")
    repo.commit("b.txt", "b\n")
    repo.commit("c.txt", "c\n")
    j = client.post("/api/tags", json={"path": str(repo)}).json()
    assert j["latest"] == "v0.1.0" and j["since"] == 2


@pytest.mark.parametrize("bad", ["", "-x", "v1..2", "has space", "end.lock", "a~b"])
def test_bad_tag_names_are_refused(run, bad):
    assert run("tag_create", tag=bad)["exit_code"] == 1


@pytest.mark.parametrize("given,url", [
    ("acme/app", "https://github.com/acme/app.git"),
    ("https://github.com/acme/app", "https://github.com/acme/app.git"),
    ("https://github.com/acme/app/tree/dev", "https://github.com/acme/app.git"),
    ("git@github.com:acme/app.git", "git@github.com:acme/app.git"),
    ("https://gitlab.com/acme/app.git", "https://gitlab.com/acme/app.git"),
])
def test_clone_url_forms(given, url):
    assert loom.clone_url(given) == url


@pytest.mark.parametrize("bad", ["file:///etc", "/local/path", "ext::sh -c id", "--upload-pack=x"])
def test_clone_refuses_odd_urls(bad):
    with pytest.raises(loom.HTTPException):
        loom.clone_url(bad)


def test_clone_checks_the_destination(client, tmp_path):
    (tmp_path / "app").mkdir()
    r = client.post("/api/clone", json={"url": "acme/app", "dest": str(tmp_path)})
    assert r.status_code == 400 and "already exists" in r.json()["detail"]
    r = client.post("/api/clone", json={"url": "acme/app", "dest": str(tmp_path / "missing")})
    assert r.status_code == 400


def test_clone_from_a_local_bare_repo(client, repo, tmp_path, monkeypatch):
    bare = tmp_path / "remote.git"
    repo.git("clone", "-q", "--bare", str(repo.path), str(bare))
    monkeypatch.setattr(loom, "clone_url", lambda u: str(bare))     # no network in tests
    dest = tmp_path / "work"
    dest.mkdir()
    j = client.post("/api/clone", json={"url": "acme/app", "dest": str(dest), "name": "app"}).json()
    assert j["exit_code"] == 0 and (dest / "app" / "README.md").exists() and j["path"].endswith("app")
