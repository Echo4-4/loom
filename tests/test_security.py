"""The guard in front of the API: localhost only, and the per-run token on every call."""
from fastapi.testclient import TestClient

import loom


def test_api_needs_the_token():
    c = TestClient(loom.app, base_url="http://127.0.0.1")
    assert c.post("/api/secret_scan", json={"path": "."}).status_code == 401


def test_other_hosts_are_refused():
    c = TestClient(loom.app, base_url="http://evil.example", headers={"X-Loom-Token": loom.TOKEN})
    assert c.post("/api/secret_scan", json={"path": "."}).status_code == 403


def test_options_cannot_be_smuggled_in_as_values(run):
    assert run("switch", branch="--orphan")["exit_code"] == 1     # need() refuses values starting with '-'
    assert run("revert", hash="--abort")["exit_code"] == 1
    assert run("stash_drop", ref="stash@{0}; rm -rf /")["exit_code"] == 1
    assert run("tag_create", tag="-d")["exit_code"] == 1


def test_command_bar_must_start_with_a_subcommand(run):
    assert run("raw", cmd="--exec-path")["exit_code"] == 1
