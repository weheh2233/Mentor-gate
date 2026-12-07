"""git 只读封装：解析 commit、取 unified diff。

只跑 rev-parse / merge-base / diff，不碰工作区和暂存区。
base/head 必须先解析成完整 SHA，用户输入永远不直接拼进命令选项。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from app.config import settings

# 约 5MB；超出时由 extractor 截断并记一条 gap
MAX_DIFF_CHARS = 5_000_000
# git show 返回给模型的文本上限，避免一次把整个提交打满上下文。
MAX_SHOW_CHARS = 8_000
# git log 最多返回多少条。
MAX_LOG_LIMIT = 50


class GitDiffError(Exception):
    """git 调用失败；消息直接展示给用户。"""


def _git_env() -> dict[str, str]:
    """隔离继承的 git 环境变量，保证输出只由命令行参数决定。

    这些变量会悄悄改变 diff 结果：
    - GIT_DIFF_OPTS：追加 -U<n> 等参数；
    - GIT_EXTERNAL_DIFF：让外部 diff 工具接管输出；
    - GIT_PAGER：强制翻页；
    - GIT_DIR / GIT_WORK_TREE：能把命令指到别的仓库；
    - GIT_CONFIG_GLOBAL：指向另一份全局配置（只 pop 会回落到 ~/.gitconfig，
      所以指向空设备才算真正关掉）。

    统一在 _run_git 处理，不靠每个调用点记得清理。
    """
    env = os.environ.copy()
    for key in ("GIT_DIFF_OPTS", "GIT_EXTERNAL_DIFF", "GIT_DIR", "GIT_WORK_TREE"):
        env.pop(key, None)
    # GIT_CONFIG_COUNT / GIT_CONFIG_KEY_n / GIT_CONFIG_VALUE_n 可以注入任意配置
    for key in list(env):
        if key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")):
            env.pop(key)
    env.pop("GIT_CONFIG_COUNT", None)
    env["GIT_PAGER"] = "cat"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def _run_git(repo: Path, args: list[str], *, timeout: float = 30.0) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_git_env(),
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitDiffError(f"执行 git 失败：{exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[:500]
        raise GitDiffError(f"git 命令失败：{detail or result.returncode}")
    return result.stdout


def ensure_repo_allowed(repo: Path) -> Path:
    """仓库必须存在，且位于允许的父目录内（未配置则不限制）。"""
    root = repo.resolve()
    if not root.is_dir():
        raise GitDiffError(f"仓库路径不存在：{repo}")
    # 优先用 per-user 仓库的父目录；旧部署只配 code_repo_root 时回落到它。
    allowed = settings.code_repo_parent.strip() or settings.code_repo_root.strip()
    if allowed:
        try:
            root.relative_to(Path(allowed).resolve())
        except ValueError as exc:
            raise GitDiffError("仓库路径不在允许的目录内") from exc
    return root


def is_git_repo(repo: Path) -> bool:
    """只读检查目录是否是 Git 仓库。"""
    try:
        _run_git(repo, ["rev-parse", "--git-dir"], timeout=5)
        return True
    except GitDiffError:
        return False


def resolve_commit(repo: Path, rev: str, *, timeout: float = 30.0) -> str:
    # --end-of-options：以 - 开头的 rev 会被当作对象名，而不是命令行选项
    out = _run_git(
        repo,
        ["rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}"],
        timeout=timeout,
    )
    return out.strip()


def log_commits(
    repo: Path,
    query: str | None = None,
    *,
    limit: int = 20,
    search_code: bool = False,
    timeout: float = 30.0,
) -> str:
    """查提交历史，返回短 sha + 日期 + subject。

    query 默认搜 commit message（--grep）；search_code=True 时用 -S 搜代码变更。
    """
    limit = max(1, min(int(limit), MAX_LOG_LIMIT))
    args = [
        "-c", "core.quotepath=false",
        "log",
        "--no-color",
        "--date=short",
        "--format=%h %ad %s",
        "-n", str(limit),
    ]
    if query:
        if search_code:
            args.extend(["-S", query])
        else:
            args.extend(["--grep", query, "--regexp-ignore-case"])
    args.append("--all")
    return _run_git(repo, args, timeout=timeout)


def show_commit(
    repo: Path,
    rev: str,
    *,
    stat_only: bool = True,
    timeout: float = 30.0,
) -> str:
    """查看单个提交；stat_only=True 只看文件统计，否则看完整 patch。"""
    sha = resolve_commit(repo, rev, timeout=timeout)
    if stat_only:
        # git show --stat --no-patch 会把 stat 也压掉，必须拆成 header + diff-tree。
        header = _run_git(
            repo, ["show", "--no-patch", "--format=fuller", sha], timeout=timeout
        )
        stat = _run_git(
            repo,
            ["diff-tree", "--root", "--no-commit-id", "--stat", "-r", sha],
            timeout=timeout,
        )
        text = header + stat
    else:
        text = _run_git(
            repo,
            ["-c", "core.quotepath=false", "show", "--no-color", sha],
            timeout=timeout,
        )
    if len(text) > MAX_SHOW_CHARS:
        return text[:MAX_SHOW_CHARS] + "\n...[输出已截断]"
    return text


def list_refs(
    repo: Path, *, limit: int = 20, timeout: float = 30.0
) -> dict[str, list]:
    """给前端表单用：分支、tag、最近提交。"""
    limit = max(1, min(int(limit), MAX_LOG_LIMIT))

    branches = _run_git(
        repo, ["for-each-ref", "--format=%(refname:short)", "refs/heads"],
        timeout=timeout,
    ).splitlines()
    tags = _run_git(
        repo, ["tag", "--sort=-creatordate"], timeout=timeout
    ).splitlines()
    log = _run_git(
        repo,
        ["log", "--all", "--date=short", "--format=%h%x09%ad%x09%s", "-n", str(limit)],
        timeout=timeout,
    )
    commits = []
    for line in log.splitlines():
        sha, date, subject = line.split("\t", 2)
        commits.append({"sha": sha, "date": date, "subject": subject})

    return {
        "branches": branches[:limit],
        "tags": tags[:limit],
        "recent_commits": commits,
    }


def resolve_merge_base(
    repo: Path, base_sha: str, head_sha: str, *, timeout: float = 30.0
) -> str:
    return _run_git(repo, ["merge-base", base_sha, head_sha], timeout=timeout).strip()


def read_unified_diff(
    repo: Path,
    base_sha: str,
    head_sha: str,
    *,
    paths: list[str] | None = None,
    timeout: float = 30.0,
) -> str:
    """取 base_sha..head_sha 的 unified diff 文本。

    注意：`git diff A..B` 等价于 `git diff A B`，比较的是两棵 tree；
    它与 `git log A..B` 的“可达性”语义不同。PR 场景只想要 head 分支引入的
    变更（base 可能已经前进），由 extractor 先算 merge-base 再传进来，
    这里不要再把调用方换回原始 base——那会显示 base 的新提交为反向变更。

    paths 非空时只取指定文件的 diff（agent 工具按需查看用），
    路径通过 `--` 分隔，避免被当成命令行选项。

    固定参数保证结果与工作区、颜色、外部 diff 驱动无关。
    下游不做 `git apply --3way`，所以不加 --full-index，保留短哈希。
    """
    args = [
        "-c", "core.quotepath=false",
        "diff",
        "--no-color",
        "--no-ext-diff",   # 不调用外部 diff 工具
        "--no-textconv",   # 不做二进制转文本，保证结果稳定
        "--find-renames",
        "-U3",
        f"{base_sha}..{head_sha}",
    ]
    if paths:
        args.extend(["--", *paths])
    return _run_git(repo, args, timeout=timeout)