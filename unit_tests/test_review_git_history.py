"""git_log / git_show 的最小回归测试：真实临时仓库，不依赖项目仓库历史。"""

from __future__ import annotations

import subprocess

from app.review.diff.git_diff import list_refs, log_commits, show_commit


def _git(repo, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _make_repo(tmp_path) -> None:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")


def test_log_commits_searches_message(tmp_path):
    _make_repo(tmp_path)
    (tmp_path / "hello.txt").write_text("hello\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "feat: alpha feature")

    text = log_commits(tmp_path, "alpha", limit=5)

    assert "feat: alpha feature" in text


def test_list_refs_returns_commit(tmp_path):
    _make_repo(tmp_path)
    (tmp_path / "hello.txt").write_text("hello\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "feat: alpha feature")

    refs = list_refs(tmp_path, limit=5)

    assert refs["branches"]
    assert refs["recent_commits"][0]["subject"] == "feat: alpha feature"


def test_show_commit_stat_only_has_no_patch(tmp_path):
    _make_repo(tmp_path)
    (tmp_path / "hello.txt").write_text("hello\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "feat: alpha feature")

    stat = show_commit(tmp_path, "HEAD", stat_only=True)
    full = show_commit(tmp_path, "HEAD", stat_only=False)

    assert "hello.txt" in stat
    assert "diff --git" not in stat
    assert "diff --git" in full