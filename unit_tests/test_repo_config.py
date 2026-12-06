"""账号仓库绑定校验测试：临时 git 仓库，不连数据库。"""

import subprocess

import pytest

from app.config import settings
from app.services.repo_config import RepoConfigError, validate_repo_path


def _git(repo, *args) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )


@pytest.fixture
def parent(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "code_repo_parent", str(tmp_path))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    return tmp_path, repo


def test_valid_repo_path_is_accepted(parent):
    _, repo = parent

    assert validate_repo_path(str(repo)) == repo.resolve()


def test_relative_path_is_rejected(parent):
    with pytest.raises(RepoConfigError, match="绝对路径"):
        validate_repo_path("repo")


def test_path_outside_parent_is_rejected(parent, tmp_path_factory):
    _, _repo = parent
    outside = tmp_path_factory.mktemp("outside")
    _git(outside, "init")

    with pytest.raises(RepoConfigError, match="允许的目录"):
        validate_repo_path(str(outside))


def test_non_git_directory_is_rejected(parent):
    tmp_path, _repo = parent
    plain = tmp_path / "plain"
    plain.mkdir()

    with pytest.raises(RepoConfigError, match="不是 Git 仓库"):
        validate_repo_path(str(plain))


def test_missing_parent_config_is_rejected(parent, monkeypatch):
    _, repo = parent
    monkeypatch.setattr(settings, "code_repo_parent", "")
    monkeypatch.setattr(settings, "code_repo_root", "")

    with pytest.raises(RepoConfigError, match="AGENT_CODE_REPO_PARENT"):
        validate_repo_path(str(repo))