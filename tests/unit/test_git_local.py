import subprocess

import pytest
from fastapi.testclient import TestClient

import sentidos.sistema_periferico as gateway
from sentidos import git_local


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    (path / "src").mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "user.name", "Test")
    git(path, "config", "commit.gpgsign", "false")
    (path / "src" / "a.py").write_text("a = 1\n" * 20, encoding="utf-8")
    (path / "b.py").write_text("b = 1\n", encoding="utf-8")
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", "init")
    return path


def states(status):
    return {change["path"]: change["state"] for change in status["changes"]}


def test_status_of_a_folder_without_repository(tmp_path):
    assert git_local.read_status(str(tmp_path))["is_repository"] is False


def test_status_lists_modified_deleted_and_untracked_files(repo):
    (repo / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
    (repo / "b.py").unlink()
    (repo / "año nuevo.txt").write_text("x", encoding="utf-8")

    status = git_local.read_status(str(repo))

    assert status["branch"] == "main"
    assert states(status) == {"src/a.py": "M", "b.py": "D", "año nuevo.txt": "U"}


def test_status_of_a_repository_without_commits(tmp_path):
    git(tmp_path, "init", "-q", "-b", "trunk")

    assert git_local.read_status(str(tmp_path))["branch"] == "trunk"


def test_status_only_covers_the_open_folder(repo):
    (repo / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
    (repo / "b.py").write_text("b = 2\n", encoding="utf-8")

    assert states(git_local.read_status(str(repo / "src"))) == {"src/a.py": "M"}


def test_status_does_not_run_the_fsmonitor_of_the_repository(repo, tmp_path):
    marker = tmp_path / "ran"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\ntouch '{marker.as_posix()}'\n", encoding="utf-8")
    hook.chmod(0o755)
    git(repo, "config", "core.fsmonitor", hook.as_posix())

    git_local.read_status(str(repo))

    assert not marker.exists()


def test_commit_takes_only_the_chosen_files(repo):
    (repo / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
    (repo / "b.py").write_text("b = 2\n", encoding="utf-8")
    (repo / "new.py").write_text("n = 1\n", encoding="utf-8")
    git(repo, "add", "b.py")

    status = git_local.commit(str(repo), ["src/a.py", "new.py"], "feat: algo")

    assert states(status) == {"b.py": "M"}
    assert git(repo, "log", "-1", "--format=%s").strip() == "feat: algo"
    assert git(repo, "show", "--name-only", "--format=").split() == ["new.py", "src/a.py"]


def test_commit_includes_deletions_and_both_sides_of_a_rename(repo):
    (repo / "b.py").unlink()
    git(repo, "mv", "src/a.py", "src/c.py")

    status = git_local.commit(str(repo), ["b.py", "src/c.py"], "refactor: mover")

    assert status["changes"] == []
    assert git(repo, "ls-files").split() == ["src/c.py"]


@pytest.mark.parametrize("files", [[], ["b.py"], ["../outside.txt"], ["*.py"]])
def test_commit_rejects_files_that_are_not_changes(repo, files):
    (repo / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")

    with pytest.raises(git_local.GitError):
        git_local.commit(str(repo), files, "x")

    assert git(repo, "rev-list", "--count", "HEAD").strip() == "1"


def test_commit_needs_a_message(repo):
    (repo / "b.py").write_text("b = 2\n", encoding="utf-8")

    with pytest.raises(git_local.GitError):
        git_local.commit(str(repo), ["b.py"], "  ")


def test_api_reports_status_commits_and_returns_git_errors(repo, monkeypatch):
    monkeypatch.setattr(gateway, "_active_workspace", str(repo))
    client = TestClient(gateway.app)
    (repo / "b.py").write_text("b = 2\n", encoding="utf-8")

    assert states(client.get("/api/workspace/git").json()) == {"b.py": "M"}
    url = "/api/workspace/git/commit"
    assert client.post(url, json={"files": "b.py", "message": "x"}).status_code == 400
    assert client.post(url, json={"files": ["nope.py"], "message": "x"}).status_code == 409
    assert client.post(url, json={"files": ["b.py"], "message": "fix: b"}).json()["changes"] == []


def test_api_commit_rejects_other_origins(repo, monkeypatch):
    monkeypatch.setattr(gateway, "_active_workspace", str(repo))
    (repo / "b.py").write_text("b = 2\n", encoding="utf-8")

    response = TestClient(gateway.app).post(
        "/api/workspace/git/commit",
        json={"files": ["b.py"], "message": "x"},
        headers={"Origin": "https://evil.example"},
    )

    assert response.status_code == 403
    assert git(repo, "rev-list", "--count", "HEAD").strip() == "1"
