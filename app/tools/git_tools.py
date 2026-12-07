"""聊天 Agent 的 git 历史工具：只读当前账号绑定仓库。"""

from __future__ import annotations

from langchain.tools import ToolRuntime, tool

from app.database import SessionLocal
from app.review.diff.git_diff import GitDiffError, log_commits, show_commit
from app.services.repo_config import RepoConfigError, resolve_user_repo


@tool
def git_log(
    runtime: ToolRuntime,
    query: str | None = None,
    limit: int = 20,
    search_code: bool = False,
) -> str:
    """查看当前账号绑定仓库的提交历史。

    query 默认匹配 commit message；用户描述的是某个功能/代码内容时，
    传 search_code=True 用 git pickaxe 搜代码变更。
    返回短 sha + 日期 + subject，用于定位要审查的 commit 范围。
    """
    user_id = int(runtime.context.user_id)
    try:
        with SessionLocal() as db:
            repo = resolve_user_repo(db, user_id)
        return log_commits(
            repo, query, limit=limit, search_code=search_code
        )
    except (RepoConfigError, GitDiffError) as exc:
        return f"错误：{exc}"


@tool
def git_show(
    runtime: ToolRuntime, rev: str, stat_only: bool = True
) -> str:
    """查看某个 commit 的文件统计或完整 patch。

    rev 可以是 sha、branch 或 tag；stat_only=False 时才返回完整 diff。
    """
    user_id = int(runtime.context.user_id)
    try:
        with SessionLocal() as db:
            repo = resolve_user_repo(db, user_id)
        return show_commit(repo, rev, stat_only=stat_only)
    except (RepoConfigError, GitDiffError) as exc:
        return f"错误：{exc}"