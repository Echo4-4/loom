"""Feature: the secret scan that runs before every commit."""
import pytest

import loom

# Fake credentials, assembled at runtime so this file itself never contains one.
AWS = "AKIA" + "Q3EGXZ7NPLW2KTRB"
GHP = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
SLACK = "xoxb-" + "123456789012-abcdefghijkl"
GOOGLE = "AIza" + "SyD-9tSrke72PouQMnMX-a7eZSW0jkFMBWY"
STRIPE = "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc"
PRIVATE = "-----BEGIN RSA " + "PRIVATE KEY-----"


@pytest.mark.parametrize("line,rule", [
    (f'aws_key = "{AWS}"', "AWS access key"),
    (f"token: {GHP}", "GitHub token"),
    (f"SLACK={SLACK}", "Slack token"),
    (f"key = '{GOOGLE}'", "Google API key"),
    (f"stripe.api_key = '{STRIPE}'", "Stripe live key"),  # loom:allow-secret (test data)
    (PRIVATE, "Private key"),
    ('db_password = "Hunter2Hunter2!"', "Hard-coded password or secret"),  # loom:allow-secret (test data)
    ("DATABASE_URL=postgres://admin:" + "s3cretpw@db.internal:5432/app", "Password in a URL"),
])
def test_detects_common_secrets(line, rule):
    found = loom.scan_text([(1, line)], "app.py")
    assert found and found[0]["rule"] == rule


@pytest.mark.parametrize("line", [
    'password = "changeme"',
    'api_key = "your-api-key"',
    'secret = "${API_SECRET}"',
    'password = os.environ["DB_PASSWORD"]',
    "password: <set-me>",
    f'aws_key = "{AWS}"  # loom:allow-secret',
    "the word password in prose is fine",
])
def test_ignores_placeholders_and_allowed_lines(line):
    assert loom.scan_text([(1, line)], "app.py") == []


def test_preview_never_shows_the_whole_secret():
    f = loom.scan_text([(3, f"token = '{GHP}'")], "x.py")[0]
    assert GHP not in f["preview"] and GHP[:4] in f["preview"]


def test_commit_is_blocked_and_nothing_is_committed(repo, run):
    before = repo.git("rev-parse", "HEAD")
    repo.write("config.py", f'AWS_KEY = "{AWS}"\n')
    repo.git("add", "config.py")
    r = run("commit", message="add config")
    assert r["exit_code"] == 1 and r["secrets"][0]["file"] == "config.py" and r["secrets"][0]["line"] == 1
    assert "secret scan" in r["command"] and r["hint"]["fixes"] == ["review_secrets"]
    assert repo.git("rev-parse", "HEAD") == before


def test_commit_anyway_after_review(repo, run):
    repo.write("config.py", f'AWS_KEY = "{AWS}"\n')
    repo.git("add", "config.py")
    assert run("commit", message="add config", allow_secrets=True)["exit_code"] == 0


def test_secret_files_are_blocked_by_name(repo, client):
    for name in (".env", "deploy/id_rsa", "infra/terraform.tfstate", "certs/server.pem"):
        repo.write(name, "x\n")
    repo.write(".env.example", "API_KEY=\n")
    repo.git("add", "-A")
    found = client.post("/api/secret_scan", json={"path": str(repo)}).json()["findings"]
    assert {f["file"] for f in found} == {".env", "deploy/id_rsa", "infra/terraform.tfstate", "certs/server.pem"}


def test_line_numbers_point_at_the_added_line(repo, client):
    repo.commit("app.py", "a\nb\nc\n")
    repo.write("app.py", f"a\nb\nc\ntoken = '{GHP}'\n")
    repo.git("add", "app.py")
    (f,) = client.post("/api/secret_scan", json={"path": str(repo)}).json()["findings"]
    assert (f["file"], f["line"]) == ("app.py", 4)


def test_typed_commit_and_amend_are_scanned_too(repo, run):
    repo.write("k.txt", f"{SLACK}\n")
    repo.git("add", "k.txt")
    assert "secrets" in run("raw", cmd="git commit -m sneaky")
    assert "secrets" in run("amend")


def test_clean_commit_goes_through(repo, run):
    repo.write("ok.py", "print('hi')\n")
    repo.git("add", "ok.py")
    assert run("commit", message="ok")["exit_code"] == 0
