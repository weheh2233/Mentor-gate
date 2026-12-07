"""只读工具测试：临时 git 仓库，直接调用工具函数。"""

import subprocess

import pytest

from app.config import settings
from app.review.agents.tools import make_review_tools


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
def tools(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "code_repo_root", "")
    monkeypatch.setattr(settings, "code_repo_parent", "")

    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "commit.gpgsign", "false")

    (path / "app").mkdir()
    (path / "app" / "x.py").write_text(
        "def f():\n    return 1\n\nVALUE = 1\n", encoding="utf-8",
    )
    (path / "app" / "other.py").write_text("OTHER = 1\n", encoding="utf-8")
    (path / "app" / "y.py").write_text("Y = 1\n", encoding="utf-8")
    base = _commit(path, "init")

    (path / "app" / "x.py").write_text(
        "def f():\n    return 2\n\nVALUE = 1\n", encoding="utf-8",
    )
    (path / "app" / "y.py").write_text("Y = 2\n", encoding="utf-8")
    (path / ".env.example").write_text("SECRET=1\n", encoding="utf-8")
    head = _commit(path, "change")

    return make_review_tools(path, base, head)


def test_git_diff_returns_numbered_lines(tools):
    git_tool, _ = tools

    out = git_tool.invoke({"paths": ["app/x.py"]})

    assert "app/x.py" in out
    assert "return 1" in out and "return 2" in out
    assert "+" in out and "-" in out
    assert "VALUE = 1" in out  # 上下文行也在


def test_git_diff_multiple_files(tools):
    git_tool, _ = tools

    out = git_tool.invoke({"paths": ["app/x.py", "app/y.py"]})

    assert "app/x.py" in out and "app/y.py" in out
    assert "return 1" in out and "return 2" in out
    assert "Y = 1" in out and "Y = 2" in out


def test_git_diff_for_unchanged_file(tools):
    git_tool, _ = tools

    out = git_tool.invoke({"paths": ["app/other.py"]})

    assert "没有这些文件的改动" in out


def test_git_diff_rejects_absolute_and_parent_paths(tools):
    git_tool, _ = tools

    assert out_error(git_tool, "C:/Windows/win.ini")
    assert out_error(git_tool, "../outside.py")


def out_error(tool, path: str) -> bool:
    return tool.invoke({"paths": [path]}).startswith("错误：")


def test_read_repo_file_returns_numbered_context(tools):
    _, read_tool = tools

    out = read_tool.invoke({
        "path": "app/x.py", "start_line": 1, "max_lines": 10,
    })

    assert "def f():" in out
    assert "return 2" in out
    assert "共 4 行" in out


def test_read_repo_file_blocks_sensitive_files(tools):
    _, read_tool = tools

    out = read_tool.invoke({"path": ".env.example"})

    assert out.startswith("错误：")