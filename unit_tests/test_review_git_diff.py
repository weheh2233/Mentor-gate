"""git 环境隔离测试：保证用户环境不能改变 diff 输出。"""

import os

from app.review.diff.git_diff import _git_env


def test_git_env_strips_output_affecting_vars(monkeypatch):
    for key in ("GIT_DIFF_OPTS", "GIT_EXTERNAL_DIFF", "GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.setenv(key, "should-be-removed")
    monkeypatch.setenv("GIT_PAGER", "less")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "diff.noprefix")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")

    env = _git_env()

    for key in ("GIT_DIFF_OPTS", "GIT_EXTERNAL_DIFF", "GIT_DIR", "GIT_WORK_TREE",
                "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"):
        assert key not in env
    assert env["GIT_PAGER"] == "cat"
    # 指向空设备而不是 pop：否则 git 会回落到 ~/.gitconfig
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"