"""Shared fixtures: a throwaway git repo, an API client, and a fake GitHub.

No test touches the network: every GitHub call goes to FakeGitHub.
"""
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import loom  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_git(tmp_path_factory, monkeypatch):
    """Each test gets its own HOME and a fixed identity, so your git config never leaks in."""
    home = tmp_path_factory.mktemp("home")
    for k, v in {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_AUTHOR_NAME": "Tester", "GIT_AUTHOR_EMAIL": "t@example.com",
                 "GIT_COMMITTER_NAME": "Tester", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(k, v)
    loom._cache.clear()


@pytest.fixture(autouse=True)
def no_real_login(monkeypatch):
    """Tests never touch your real keychain or GitHub login."""
    monkeypatch.setattr(loom, "GH_LOGIN", loom.GitHubLogin("Iv-test", "loom-test", store=loom.MemoryStore(),
                                                           post=_offline, api=_offline))


def _offline(*a, **k):
    raise loom.LoginError("offline", loom.OFFLINE)


def git(cwd, *args, check=True):
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and p.returncode:
        raise AssertionError(f"git {' '.join(args)} failed: {p.stderr}")
    return p.stdout.strip()


class Repo:
    def __init__(self, path):
        self.path = Path(path)

    def __str__(self):
        return str(self.path)

    def git(self, *args, check=True):
        return git(self.path, *args, check=check)

    def write(self, name, text):
        f = self.path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        return f

    def commit(self, name, text, msg=None):
        self.write(name, text)
        self.git("add", "--", name)
        self.git("commit", "-q", "-m", msg or f"edit {name}")
        return self.git("rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    r = Repo(tmp_path / "repo")
    r.path.mkdir()
    r.git("init", "-q", "-b", "main")
    r.commit("README.md", "hello\n", "first commit")
    r.git("remote", "add", "origin", "https://github.com/acme/app.git")
    return r


@pytest.fixture
def client():
    return TestClient(loom.app, base_url="http://127.0.0.1", headers={"X-Loom-Token": loom.TOKEN})


@pytest.fixture
def run(client, repo):
    """run("commit", message="x") -> the /api/run result for the test repo."""
    def call(action, **args):
        r = client.post("/api/run", json={"path": str(repo), "action": action, "args": args})
        if r.status_code == 400:        # refused input: the page shows it as a failed command card
            return {"exit_code": 1, "stderr": r.json()["detail"], "refused": True}
        assert r.status_code == 200, r.text
        return r.json()
    return call


class FakeGitHub:
    """Answers loom.gh / loom.gh_raw from a table of (method, path regex) -> response or function."""

    def __init__(self):
        self.routes, self.calls = [], []

    def on(self, method, pattern, response):
        self.routes.insert(0, (method, re.compile(pattern + r"$"), response))
        return self

    def __call__(self, path, token, method="GET", body=None):
        self.calls.append({"method": method, "path": path, "token": token, "body": body})
        for m, rx, resp in self.routes:
            if m == method and rx.match(path.split("?")[0]):
                out = resp(path, body) if callable(resp) else resp
                if isinstance(out, Exception):
                    raise out
                return out
        raise loom.HTTPException(400, f"not found (fake GitHub has no route for {method} {path})")

    def raw(self, path, token):
        return self(path, token)

    def sent(self, method, pattern):
        rx = re.compile(pattern + r"$")
        return [c for c in self.calls if c["method"] == method and rx.match(c["path"].split("?")[0])]


@pytest.fixture
def fake_gh(monkeypatch):
    f = FakeGitHub()
    monkeypatch.setattr(loom, "gh", f)
    monkeypatch.setattr(loom, "gh_raw", f.raw)
    return f
