"""提取器端到端测试：用真实的临时 git 仓库。"""

import json
import subprocess

import pytest

from app.config import settings
from app.review.diff.extractor import extract_change_facts
from app.review.diff.git_diff import GitDiffError


def _git(repo, *args) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    return result.stdout


def _commit(repo, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    # 测试仓库在 tmp 下，不受真实 repo 父目录/根目录限制
    monkeypatch.setattr(settings, "code_repo_root", "")
    monkeypatch.setattr(settings, "code_repo_parent", "")

    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "commit.gpgsign", "false")

    # 第一个 commit：基线
    (path / "app").mkdir()
    (path / "app" / "x.py").write_text("def old_func():\n    return 1\n", encoding="utf-8")
    (path / "requirements.txt").write_text("httpx==0.26.0\n", encoding="utf-8")
    base = _commit(path, "init")

    # 第二个 commit：改代码 / 配置 / 依赖 / 迁移 / 测试
    (path / "app" / "x.py").write_text("def new_func():\n    return 2\n", encoding="utf-8")
    (path / ".env.example").write_text("NEW_KEY=1\n", encoding="utf-8")
    (path / "requirements.txt").write_text("httpx==0.27.0\n", encoding="utf-8")

    versions = path / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "2026_01_add.py").write_text(
        'revision = "abc123"\n'
        'down_revision = "def456"\n\n'
        "def upgrade():\n"
        '    op.add_column("users", sa.Column("nickname", sa.String()))\n',
        encoding="utf-8",
    )

    (path / "unit_tests").mkdir()
    (path / "unit_tests" / "test_new.py").write_text(
        "def test_new_feature():\n    assert True\n", encoding="utf-8",
    )
    head = _commit(path, "change")
    return path, base, head


def test_extract_change_facts_end_to_end(repo):
    path, base, head = repo
    data = extract_change_facts(path, base, head).to_dict()

    assert (data["base"], data["head"], data["merge_base"]) == (base, head, base)
    assert [f["path"] for f in data["files"]] == [
        ".env.example",
        "alembic/versions/2026_01_add.py",
        "app/x.py",
        "requirements.txt",
        "unit_tests/test_new.py",
    ]
    # 新增文件里的顶层函数也会被记录（迁移的 upgrade、测试用例），这是召回优先的预期
    assert {(s["name"], s["change"]) for s in data["symbols"]} == {
        ("new_func", "added"),
        ("old_func", "removed"),
        ("upgrade", "added"),
        ("test_new_feature", "added"),
    }
    assert [(c["key"], c["new_value"]) for c in data["config_keys"]] == [
        ("NEW_KEY", "1"),
    ]
    assert data["migrations"][0]["revision"] == "abc123"
    assert data["migrations"][0]["operations"] == ["add_column"]
    assert [(d["name"], d["old_version"], d["new_version"])
            for d in data["dependencies"]] == [
        ("httpx", "==0.26.0", "==0.27.0"),
    ]
    assert data["tests_touched"][0]["test_names"] == ["test_new_feature"]
    assert data["gaps"] == []


def test_two_runs_produce_identical_json(repo):
    path, base, head = repo
    first = json.dumps(extract_change_facts(path, base, head).to_dict(), ensure_ascii=False)
    second = json.dumps(extract_change_facts(path, base, head).to_dict(), ensure_ascii=False)

    assert first == second


def test_working_tree_changes_do_not_affect_result(repo):
    path, base, head = repo
    before = extract_change_facts(path, base, head).to_dict()

    # 只改工作区，不提交：结果必须不变
    (path / "app" / "x.py").write_text("dirty = True\n", encoding="utf-8")
    after = extract_change_facts(path, base, head).to_dict()

    assert after == before


def test_same_commit_gives_empty_facts(repo):
    path, base, _head = repo
    facts = extract_change_facts(path, base, base)

    assert facts.files == ()
    assert facts.gaps == ()


@pytest.mark.parametrize("rev", ["does-not-exist", "--output=/tmp/x"])
def test_bad_revision_raises_git_error(repo, rev):
    path, _base, head = repo
    with pytest.raises(GitDiffError):
        extract_change_facts(path, rev, head)


def test_repo_outside_allowed_root_is_rejected(repo, tmp_path, monkeypatch):
    path, base, head = repo
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setattr(settings, "code_repo_root", str(allowed))

    with pytest.raises(GitDiffError):
        extract_change_facts(path, base, head)