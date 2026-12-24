"""Feature: workflow templates for tests, Docker and Terraform."""
import pytest

yaml = pytest.importorskip("yaml")


def tpl(client, repo, id, write=False, **options):
    return client.post("/api/ci/template", json={"path": str(repo), "id": id, "options": options, "write": write})


@pytest.mark.parametrize("marker,stack,cmd", [
    ("requirements.txt", "python", "pytest"), ("package.json", "node", "npm test"),
    ("go.mod", "go", "go test ./..."), ("Cargo.toml", "rust", "cargo test"),
])
def test_tests_template_fits_the_project(client, repo, marker, stack, cmd):
    repo.write(marker, "{}\n")
    j = tpl(client, repo, "tests").json()
    assert j["stack"] == stack and cmd in j["text"] and j["notes"] == []
    doc = yaml.safe_load(j["text"])
    assert set(doc[True]) == {"push", "pull_request", "workflow_dispatch"}      # yaml reads `on:` as True
    assert doc[True]["push"]["branches"] == ["main"]


def test_unknown_project_gets_a_note(client, repo):
    assert tpl(client, repo, "tests").json()["notes"]


def test_docker_template(client, repo):
    j = tpl(client, repo, "docker").json()
    assert j["notes"] and "Dockerfile" in j["notes"][0]
    repo.write("Dockerfile", "FROM scratch\n")
    j = tpl(client, repo, "docker").json()
    doc = yaml.safe_load(j["text"])
    steps = doc["jobs"]["build"]["steps"]
    assert any("docker/build-push-action" in s.get("uses", "") for s in steps)
    assert doc["permissions"]["packages"] == "write" and j["notes"] == []


def test_terraform_template_waits_for_an_approval(client, repo):
    repo.write("infra/main.tf", 'terraform {}\n')
    j = tpl(client, repo, "terraform", environment="prod").json()
    doc = yaml.safe_load(j["text"])
    assert j["tf_dirs"] == ["infra"] and doc["defaults"]["run"]["working-directory"] == "infra"
    assert doc["jobs"]["apply"]["environment"] == "prod" and doc["jobs"]["apply"]["needs"] == "plan"
    assert "terraform plan" in j["text"] and "workflow_dispatch" in doc[True]


def test_write_and_refuse_to_overwrite(client, repo):
    repo.write("requirements.txt", "")
    assert tpl(client, repo, "tests", write=True).status_code == 200
    assert (repo.path / ".github/workflows/tests.yml").exists()
    r = tpl(client, repo, "tests", write=True)
    assert r.status_code == 400 and "already exists" in r.json()["detail"]
    assert client.post("/api/ci/template", json={"path": str(repo), "id": "tests", "write": True, "overwrite": True}).status_code == 200


@pytest.mark.parametrize("id,opt", [("docker", {"context": "../x"}), ("terraform", {"dir": "a/../../b"}),
                                     ("terraform", {"environment": "prod; rm"}), ("nope", {})])
def test_template_input_is_checked(client, repo, id, opt):
    assert tpl(client, repo, id, **opt).status_code == 400


def test_template_list(client):
    assert [t["id"] for t in client.get("/api/ci/templates").json()] == ["tests", "docker", "terraform"]
