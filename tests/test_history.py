"""Feature: blame and file history."""


def test_blame_attributes_each_line(repo, client):
    h1 = repo.commit("f.txt", "one\ntwo\n", "start")
    h2 = repo.commit("f.txt", "one\nTWO\nthree\n", "change two")
    j = client.post("/api/blame", json={"path": str(repo), "file": "f.txt"}).json()
    assert [(x["t"], x["h"]) for x in j["lines"]] == [("one", h1), ("TWO", h2), ("three", h2)]
    assert j["commits"][h2]["summary"] == "change two" and j["commits"][h2]["author"] == "Tester"


def test_blame_marks_uncommitted_lines(repo, client):
    repo.commit("f.txt", "one\n")
    repo.write("f.txt", "one\nnew\n")
    j = client.post("/api/blame", json={"path": str(repo), "file": "f.txt"}).json()
    assert j["commits"][j["lines"][1]["h"]]["uncommitted"]


def test_blame_at_an_older_commit(repo, client):
    h1 = repo.commit("f.txt", "old\n")
    repo.commit("f.txt", "new\n")
    j = client.post("/api/blame", json={"path": str(repo), "file": "f.txt", "rev": h1}).json()
    assert j["lines"][0]["t"] == "old"


def test_blame_stays_inside_the_repo(repo, client):
    assert client.post("/api/blame", json={"path": str(repo), "file": "../../etc/passwd"}).status_code == 400


def test_history_follows_renames(repo, client):
    repo.commit("old.py", "x = 1\n", "add old")
    repo.git("mv", "old.py", "new.py")
    repo.git("commit", "-q", "-m", "rename")
    repo.commit("new.py", "x = 2\n", "change")
    j = client.post("/api/file_history", json={"path": str(repo), "file": "new.py"}).json()
    assert [c["subject"] for c in j["commits"]] == ["change", "rename", "add old"]
    assert j["commits"][-1]["file"] == "old.py" and j["commits"][1]["change"] == "R"


def test_show_one_file_at_a_commit(repo, client):
    h = repo.commit("f.txt", "hello\n", "add f")
    repo.commit("g.txt", "other\n")
    out = client.post("/api/show_file", json={"path": str(repo), "hash": h, "file": "f.txt"}).json()["stdout"]
    assert "+hello" in out and "g.txt" not in out


def test_show_file_rejects_bad_input(repo, client):
    assert client.post("/api/show_file", json={"path": str(repo), "hash": "HEAD;ls", "file": "f"}).status_code == 400
