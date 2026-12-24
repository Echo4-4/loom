"""Login with GitHub: device flow, keychain storage, refresh, repos, and no token leaks.
GitHub is faked; time is a fake clock, so every step is exact."""
import base64
import json
import threading
import time
import urllib.request

import pytest

import loom

# Fake tokens, built at runtime so the secret scan has nothing to find in this file.
ACCESS1, ACCESS2 = "ghu_" + "A" * 36, "ghu_" + "B" * 36
REFRESH1, REFRESH2 = "ghr_" + "C" * 76, "ghr_" + "D" * 76
DEVICE = "dev_" + "E" * 36
SECRETS = (ACCESS1, ACCESS2, REFRESH1, REFRESH2, DEVICE)


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t

    def tick(self, s):
        self.t += s


class FakeGitHub:
    """post(url, fields) for github.com/login/*, api(path, token) for api.github.com."""
    def __init__(self):
        self.token_answers = []          # queued answers for /login/oauth/access_token
        self.posts, self.gets = [], []
        self.device = {"device_code": DEVICE, "user_code": "WDJB-MJHT", "verification_uri": "https://github.com/login/device",
                       "expires_in": 900, "interval": 5}
        self.user = {"login": "octo", "name": "Octo Cat", "avatar_url": "https://avatars.githubusercontent.com/u/1?v=4", "id": 1}
        self.pages = {}
        self.delay = 0

    def post(self, url, fields):
        self.posts.append((url, dict(fields)))
        if self.delay:
            time.sleep(self.delay)
        if url == loom.LOGIN_DEVICE_URL:
            return dict(self.device)
        a = self.token_answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    def api(self, path, token):
        self.gets.append((path, token))
        if path == "/user":
            return self.user
        if path in self.pages:
            a = self.pages[path]
            if isinstance(a, Exception):
                raise a
            return a
        raise loom.LoginError("not_found", "Not Found")

    def token_ok(self, access=ACCESS1, refresh=REFRESH1, expires_in=28800):
        return {"access_token": access, "token_type": "bearer", "expires_in": expires_in, "refresh_token": refresh,
                "refresh_token_expires_in": 15897600}

    def token_calls(self):
        return [f for u, f in self.posts if u == loom.LOGIN_TOKEN_URL]


@pytest.fixture
def fake():
    return FakeGitHub()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store():
    return loom.MemoryStore()


@pytest.fixture
def login(fake, clock, store, monkeypatch):
    lg = loom.GitHubLogin("Iv23-test", "loom-by-echo404", store=store, post=fake.post, api=fake.api, clock=clock)
    monkeypatch.setattr(loom, "GH_LOGIN", lg)
    return lg


def logged_in(login, fake, clock, expires_in=28800):
    login.start()
    fake.token_answers.append(fake.token_ok(expires_in=expires_in))
    clock.tick(5)
    assert login.poll()["status"] == "ok"


# ---- configuration ----------------------------------------------------------------
def test_defaults_and_env_overrides(tmp_path):
    import os, subprocess, sys
    code = "import loom; print(loom.GITHUB_CLIENT_ID, loom.GITHUB_APP_SLUG)"
    env = {**os.environ, "PYTHONPATH": str(loom.HERE)}
    env.pop("LOOM_GITHUB_CLIENT_ID", None); env.pop("LOOM_GITHUB_APP_SLUG", None)
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=tmp_path).stdout.split()
    assert out == ["Iv23liKZ8eyQVXIi3l0g", "loom-by-echo404"]
    env.update(LOOM_GITHUB_CLIENT_ID="Iv-mine", LOOM_GITHUB_APP_SLUG="my-app")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=tmp_path).stdout.split()
    assert out == ["Iv-mine", "my-app"]


def test_no_client_secret_is_ever_sent(login, fake, clock):
    logged_in(login, fake, clock)
    clock.tick(28800)
    fake.token_answers.append(fake.token_ok(ACCESS2, REFRESH2))
    login.access_token()
    sent = set().union(*(f.keys() for _, f in fake.posts))
    assert sent == {"client_id", "device_code", "grant_type", "refresh_token"}
    assert "client_secret" not in (loom.HERE / "loom.py").read_text()


def test_login_post_sends_a_form_to_github_with_json_accept(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def read(self): return b'{"device_code":"x","user_code":"Y"}'

    def urlopen(req, timeout):
        seen.update(url=req.full_url, data=req.data.decode(), accept=req.get_header("Accept"), method=req.get_method())
        return Resp()
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert loom.login_post(loom.LOGIN_DEVICE_URL, {"client_id": "Iv1"})["user_code"] == "Y"
    assert seen == {"url": "https://github.com/login/device/code", "data": "client_id=Iv1", "accept": "application/json", "method": "POST"}
    with pytest.raises(loom.LoginError):
        loom.login_post("https://evil.example/login", {"client_id": "Iv1"})


def test_no_internet_is_a_clear_error(monkeypatch):
    def urlopen(req, timeout):
        raise urllib.error.URLError("Name or service not known")
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(loom.LoginError) as e:
        loom.login_post(loom.LOGIN_DEVICE_URL, {"client_id": "Iv1"})
    assert e.value.code == "offline" and "internet" in e.value.message


# ---- device flow --------------------------------------------------------------------
def test_start_returns_only_what_the_page_needs(login, fake):
    s = login.start()
    assert s == {"user_code": "WDJB-MJHT", "verification_uri": "https://github.com/login/device", "expires_in": 900, "interval": 5}
    assert fake.posts[0] == (loom.LOGIN_DEVICE_URL, {"client_id": "Iv23-test"})
    assert login.status()["pending"] is True


def test_success(login, fake, clock, store):
    login.start()
    fake.token_answers.append(fake.token_ok())
    clock.tick(5)
    r = login.poll()
    assert r["status"] == "ok" and r["login"] == "octo" and "access_token" not in r
    assert fake.token_calls()[0] == {"client_id": "Iv23-test", "device_code": DEVICE,
                                     "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}
    st = login.status()
    assert st["connected"] and st["login"] == "octo" and not st["pending"]
    saved = json.loads(store.get())
    assert saved["access_token"] == ACCESS1 and saved["refresh_token"] == REFRESH1
    assert saved["expires_at"] == clock() + 28800 and saved["refresh_expires_at"] == clock() + 15897600
    assert login.access_token() == ACCESS1


def test_pending_respects_the_interval(login, fake, clock):
    login.start()
    assert login.poll() == {"status": "pending", "retry_in": 5}          # too early: GitHub not asked
    assert fake.token_calls() == []
    fake.token_answers.append({"error": "authorization_pending"})
    clock.tick(5)
    assert login.poll()["status"] == "pending"
    assert len(fake.token_calls()) == 1
    clock.tick(4)
    assert login.poll()["status"] == "pending" and len(fake.token_calls()) == 1


def test_slow_down_adds_five_seconds(login, fake, clock):
    login.start()
    fake.token_answers += [{"error": "slow_down", "interval": 10}, {"error": "authorization_pending"}]
    clock.tick(5)
    r = login.poll()
    assert r["status"] == "pending" and r["retry_in"] == 10 and r["slowed"]
    clock.tick(9)
    login.poll()
    assert len(fake.token_calls()) == 1                                    # still waiting
    clock.tick(1)
    login.poll()
    assert len(fake.token_calls()) == 2


def test_slow_down_without_interval_still_adds_five(login, fake, clock):
    login.start()
    fake.token_answers.append({"error": "slow_down"})
    clock.tick(5)
    assert login.poll()["retry_in"] == 10


@pytest.mark.parametrize("err,status,words", [
    ("expired_token", "expired", "expired"),
    ("access_denied", "denied", "cancelled"),
    ("device_flow_disabled", "disabled", "Enable Device Flow"),
    ("incorrect_device_code", "error", "refused"),
])
def test_flow_endings(login, fake, clock, err, status, words):
    login.start()
    fake.token_answers.append({"error": err})
    clock.tick(5)
    r = login.poll()
    assert r["status"] == status and words in r["message"]
    assert login.poll() == {"status": "idle"} and not login.status()["connected"]


def test_code_expires_locally(login, fake, clock):
    login.start()
    clock.tick(901)
    assert login.poll()["status"] == "expired" and fake.token_calls() == []


def test_offline_while_polling_keeps_waiting(login, fake, clock):
    login.start()
    fake.token_answers += [loom.LoginError("offline", loom.OFFLINE), fake.token_ok()]
    clock.tick(5)
    assert login.poll()["status"] == "offline"
    clock.tick(5)
    assert login.poll()["status"] == "ok"


def test_cancel(login, clock):
    login.start()
    assert login.cancel() is True
    clock.tick(5)
    assert login.poll() == {"status": "idle"}


def test_start_errors(login, fake):
    fake.device = {"error": "device_flow_disabled"}
    with pytest.raises(loom.LoginError) as e:
        login.start()
    assert "Enable Device Flow" in e.value.message


# ---- refresh ------------------------------------------------------------------------
def test_refresh_shortly_before_expiry_saves_the_new_refresh_token(login, fake, clock, store):
    logged_in(login, fake, clock)
    clock.tick(28800 - 600)
    assert login.access_token() == ACCESS1 and len(fake.token_calls()) == 1   # 10 min left: no refresh
    clock.tick(400)                                                           # under 5 minutes left
    fake.token_answers.append(fake.token_ok(ACCESS2, REFRESH2))
    assert login.access_token() == ACCESS2
    assert fake.token_calls()[-1] == {"client_id": "Iv23-test", "grant_type": "refresh_token", "refresh_token": REFRESH1}
    assert json.loads(store.get())["refresh_token"] == REFRESH2


def test_only_one_refresh_at_a_time(login, fake, clock):
    logged_in(login, fake, clock)
    clock.tick(28800 - 60)
    fake.token_answers.append(fake.token_ok(ACCESS2, REFRESH2))
    fake.delay = 0.2
    got = []
    ts = [threading.Thread(target=lambda: got.append(login.access_token())) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert got == [ACCESS2] * 5
    assert sum(1 for f in fake.token_calls() if f.get("grant_type") == "refresh_token") == 1


def test_failed_refresh_asks_to_log_in_again(login, fake, clock, store):
    logged_in(login, fake, clock)
    clock.tick(28800)
    fake.token_answers.append({"error": "bad_refresh_token"})
    assert login.access_token() == ""
    st = login.status()
    assert not st["connected"] and "Log in again" in st["problem"] and store.get() is None


def test_refresh_while_offline_keeps_a_still_valid_token(login, fake, clock):
    logged_in(login, fake, clock)
    clock.tick(28800 - 100)
    fake.token_answers.append(loom.LoginError("offline", loom.OFFLINE))
    assert login.access_token() == ACCESS1 and login.status()["connected"]


def test_401_refreshes_once_and_retries(login, fake, clock):
    logged_in(login, fake, clock)
    calls = []

    def api(path, token):
        calls.append(token)
        if token == ACCESS1:
            raise loom.LoginError("unauthorized", "Bad credentials")
        return {"ok": True}
    login.api = api
    fake.token_answers.append(fake.token_ok(ACCESS2, REFRESH2))
    assert login.call("/user/installations") == {"ok": True} and calls == [ACCESS1, ACCESS2]


def test_tokens_that_never_expire(login, fake, clock):
    login.start()
    fake.token_answers.append({"access_token": ACCESS1, "token_type": "bearer"})
    clock.tick(5)
    login.poll()
    clock.tick(10 ** 7)
    assert login.access_token() == ACCESS1


# ---- logout, storage ----------------------------------------------------------------
def test_logout(login, fake, clock, store):
    logged_in(login, fake, clock)
    login.logout()
    assert store.get() is None and login.access_token() == "" and not login.status()["connected"]


class FakeKeyring:
    def __init__(self, priority=5, broken=False):
        self.data, self.priority, self.broken = {}, priority, broken

    def get_keyring(self):
        return self

    def get_password(self, s, u):
        return self.data.get((s, u))

    def set_password(self, s, u, v):
        if self.broken:
            raise RuntimeError("keychain locked")
        self.data[(s, u)] = v

    def delete_password(self, s, u):
        self.data.pop((s, u), None)


def test_keychain_is_used_when_there_is_one(monkeypatch, fake, clock):
    kr = FakeKeyring()
    monkeypatch.setitem(__import__("sys").modules, "keyring", kr)
    st = loom.make_store()
    assert st.kind == "keychain"
    lg = loom.GitHubLogin("Iv23-test", "x", store=st, post=fake.post, api=fake.api, clock=clock)
    logged_in(lg, fake, clock)
    assert json.loads(kr.data[("loom", "github-login")])["access_token"] == ACCESS1
    again = loom.GitHubLogin("Iv23-test", "x", store=loom.make_store(), post=fake.post, api=fake.api, clock=clock)
    assert again.status()["login"] == "octo"                    # survives a restart
    assert loom.GitHubLogin("Iv-other", "x", store=loom.make_store()).status()["connected"] is False


def test_no_keychain_means_memory_and_a_note(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "keyring", FakeKeyring(priority=0))
    st = loom.make_store()
    assert st.kind == "memory" and "memory only" in st.note


def test_keychain_failure_falls_back_to_memory(monkeypatch, fake, clock):
    monkeypatch.setitem(__import__("sys").modules, "keyring", FakeKeyring(broken=True))
    lg = loom.GitHubLogin("Iv23-test", "x", store=loom.make_store(), post=fake.post, api=fake.api, clock=clock)
    logged_in(lg, fake, clock)
    st = lg.status()
    assert st["connected"] and st["storage"] == "memory" and "memory only" in st["storage_note"]


# ---- repos -----------------------------------------------------------------------------
def repo(n, owner="octo"):
    return {"full_name": f"{owner}/r{n}", "private": n % 2 == 0, "description": "", "default_branch": "main",
            "html_url": f"https://github.com/{owner}/r{n}", "clone_url": "", "pushed_at": f"2026-12-{(n % 28) + 1:02d}T00:00:00Z",
            "owner": {"login": owner}}


def test_repos_across_installations_and_pages(login, fake, clock):
    logged_in(login, fake, clock)
    insts = [{"id": i, "account": {"login": f"acct{i}"}, "repository_selection": "selected"} for i in range(100)] 
    fake.pages["/user/installations?per_page=100&page=1"] = {"installations": insts}
    fake.pages["/user/installations?per_page=100&page=2"] = {"installations": [{"id": 500, "account": {"login": "org"}}]}
    for i in range(100):
        fake.pages[f"/user/installations/{i}/repositories?per_page=100&page=1"] = {"repositories": []}
    fake.pages["/user/installations/500/repositories?per_page=100&page=1"] = {"repositories": [repo(n, "org") for n in range(100)]}
    fake.pages["/user/installations/500/repositories?per_page=100&page=2"] = {"repositories": [repo(100, "org"), repo(1, "org")]}
    j = login.repos()
    assert len(j["installations"]) == 101 and len(j["repos"]) == 101          # deduplicated
    assert j["install_url"] == "https://github.com/apps/loom-by-echo404/installations/new"
    assert all(t == ACCESS1 for _, t in fake.gets)


def test_repos_need_a_login(login):
    with pytest.raises(loom.LoginError) as e:
        login.repos()
    assert e.value.code == "not_logged_in"


# ---- routes ----------------------------------------------------------------------------
def test_routes_need_the_loom_token(login):
    from fastapi.testclient import TestClient
    c = TestClient(loom.app, base_url="http://127.0.0.1")
    for m, url in [("get", "/api/gh/login/status"), ("post", "/api/gh/login/start"), ("post", "/api/gh/login/poll"),
                   ("post", "/api/gh/login/cancel"), ("post", "/api/gh/login/logout"), ("get", "/api/gh/login/repos")]:
        assert getattr(c, m)(url).status_code == 401


def test_full_flow_over_http_never_shows_a_token(client, login, fake, clock, tmp_path, monkeypatch, caplog, capsys):
    caplog.set_level("DEBUG")
    monkeypatch.setenv("LOOM_CONFIG", str(tmp_path / "settings.json"))
    texts = []
    keep = lambda r: texts.append(r.text) or r
    s = keep(client.post("/api/gh/login/start")).json()
    assert set(s) == {"user_code", "verification_uri", "expires_in", "interval"}
    keep(client.post("/api/gh/login/poll"))
    fake.token_answers.append(fake.token_ok())
    clock.tick(5)
    assert keep(client.post("/api/gh/login/poll")).json()["status"] == "ok"
    st = keep(client.get("/api/gh/login/status")).json()
    assert st["connected"] and st["login"] == "octo"
    fake.pages["/user/installations?per_page=100&page=1"] = {"installations": [{"id": 7, "account": {"login": "octo"}}]}
    fake.pages["/user/installations/7/repositories?per_page=100&page=1"] = {"repositories": [repo(1)]}
    assert keep(client.get("/api/gh/login/repos")).json()["repos"][0]["full_name"] == "octo/r1"
    # the page tries to save settings with a token in them: it's scrubbed
    keep(client.put("/api/settings", json={"version": 1, "github": {"access_token": ACCESS1, "refresh_token": REFRESH1}, "x": 1}))
    keep(client.get("/api/settings"))
    keep(client.post("/api/gh/login/logout"))
    keep(client.get("/api/gh/login/status"))
    blob = "\n".join(texts) + (tmp_path / "settings.json").read_text() + caplog.text + "".join(capsys.readouterr())
    for s in SECRETS:
        assert s not in blob


def test_poll_route_reports_states(client, login, fake, clock):
    client.post("/api/gh/login/start")
    fake.token_answers.append({"error": "access_denied"})
    clock.tick(5)
    assert client.post("/api/gh/login/poll").json()["status"] == "denied"
    assert client.post("/api/gh/login/poll").json() == {"status": "idle"}


def test_start_route_offline(client):
    r = client.post("/api/gh/login/start")
    assert r.status_code == 400 and "internet" in r.json()["detail"]


# ---- the login is used for GitHub, and only for GitHub ---------------------------------------
class Capture:
    def __init__(self, body=b"{}"):
        self.reqs, self.body = [], body

    def __call__(self, req, timeout=None):
        self.reqs.append(req)
        body = self.body

        class R:
            def __enter__(s): return s
            def __exit__(s, *a): pass
            def read(s, n=-1): return body
        return R()


def test_api_calls_use_the_login_and_a_pasted_token_wins(login, fake, clock, monkeypatch):
    logged_in(login, fake, clock)
    cap = Capture()
    monkeypatch.setattr(urllib.request, "urlopen", cap)
    loom.gh("/repos/a/b", "")
    loom.gh("/repos/a/b", "ghp_pasted")
    assert [r.get_header("Authorization") for r in cap.reqs] == ["Bearer " + ACCESS1, "Bearer ghp_pasted"]
    assert {r.host for r in cap.reqs} == {"api.github.com"}


def test_no_login_no_auth_header(monkeypatch):
    cap = Capture()
    monkeypatch.setattr(urllib.request, "urlopen", cap)
    loom.gh("/repos/a/b", "")
    assert cap.reqs[0].get_header("Authorization") is None


def test_git_gets_the_login_only_for_github(login, fake, clock, repo, monkeypatch):
    logged_in(login, fake, clock)
    env, red = loom.login_git_env()
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader" and ACCESS1 in red
    def match(url):
        return loom.run_git(["config", "--get-urlmatch", "http.extraHeader", url], str(repo), extra_env=env)["stdout"].strip()
    want = "Authorization: Basic " + base64.b64encode(f"x-access-token:{ACCESS1}".encode()).decode()
    assert match("https://github.com/acme/app.git") == want
    for other in ("https://gitlab.com/acme/app.git", "https://github.com.evil.io/x.git", "http://github.com/x.git"):
        assert match(other) == ""
    # anything git prints is redacted
    out = loom.run_git(["config", "--get-urlmatch", "http.extraHeader", "https://github.com/a/b"], str(repo), extra_env=env, redact=red)
    assert ACCESS1 not in out["stdout"] and want.split()[-1] not in out["stdout"] and "***" in out["stdout"]


def test_git_net_prefers_a_pasted_token(login, fake, clock, repo, monkeypatch):
    logged_in(login, fake, clock)
    seen = []
    monkeypatch.setattr(loom, "run_git", lambda args, cwd, timeout=60, extra_env=None, redact=(): seen.append(extra_env) or {})
    loom.git_net(["fetch"], str(repo), "ghp_pasted")
    loom.git_net(["fetch"], str(repo), "")
    assert seen[0]["GIT_CONFIG_KEY_0"] == "http.extraHeader" and "ghp_pasted" not in seen[1]["GIT_CONFIG_VALUE_0"]
    assert seen[1]["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"


def test_without_login_git_net_sends_nothing(repo, monkeypatch):
    seen = []
    monkeypatch.setattr(loom, "run_git", lambda args, cwd, timeout=60, extra_env=None, redact=(): seen.append(extra_env) or {})
    loom.git_net(["fetch"], str(repo), "")
    assert seen == [{}]


def test_404_with_login_points_at_repo_access(login, fake, clock, monkeypatch):
    logged_in(login, fake, clock)

    def urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(loom.HTTPException) as e:
        loom.gh("/repos/a/secret", "")
    assert "Choose repositories" in e.value.detail


def test_doctor_explains_auth_and_workflow_errors():
    h = loom.explain("fatal: Authentication failed for 'https://github.com/a/b.git/'")
    assert "login" in h["fixes"] and "focus_token" in h["fixes"]
    h = loom.explain("! [remote rejected] main -> main (refusing to allow a Personal Access Token to create or update "
                     "workflow `.github/workflows/tests.yml` without `workflow` scope)")
    assert h["title"] == "This push changes a GitHub Actions workflow"
    h = loom.explain("refusing to allow a GitHub App to create or update workflow `.github/workflows/x.yml` without `workflows` permission")
    assert h["title"] == "This push changes a GitHub Actions workflow"
