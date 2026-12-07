"""聊天 Agent 的审查工具：启动 job / 查询状态。

release_review 是 fire-and-return：只建 job，报告由 worker 异步生成。
启动前必须经过 HITL 审批（配置在 app/agents/bot.py）。
"""

from __future__ import annotations

import json

from langchain.tools import ToolRuntime, tool

from app.database import SessionLocal
from app.review.jobs import queue as jobs
from app.review.diff.git_diff import GitDiffError
from app.review.jobs.service import submit_job
from app.services.repo_config import RepoConfigError


@tool
def release_review(
    runtime: ToolRuntime,
    base: str,
    head: str,
    repo: str | None = None,
    client_request_id: str | None = None,
) -> str:
    """启动发布风险审查任务，立即返回 job_id。

    只有用户明确要求“跑发布风险审查 / 生成审查报告”，并且已经给出或确认了
    commit 范围时才调用。用户只是模糊描述过去改动时，先用 git_log / git_show
    查清范围并让用户确认，不要擅自启动审查。

    base / head 可以是 commit、branch 或 tag；repo 默认使用当前账号绑定仓库。
    返回 job_id 后，报告由后台 worker 生成，可通过审查记录查看。
    """
    user_id = int(runtime.context.user_id)
    try:
        with SessionLocal() as db:
            job = submit_job(
                db,
                user_id=user_id,
                repo=repo,
                base=base,
                head=head,
                client_request_id=client_request_id,
            )
    except (RepoConfigError, GitDiffError, PermissionError, ValueError) as exc:
        return f"错误：{exc}"

    return json.dumps(
        {"job_id": job.job_id, "status": job.status}, ensure_ascii=False
    )


@tool
def get_review_status(runtime: ToolRuntime, job_id: str) -> str:
    """查询当前用户某个审查任务的进度和报告位置。"""
    user_id = int(runtime.context.user_id)
    with SessionLocal() as db:
        job = jobs.get_job(db, job_id)

    if job is None or job.user_id != user_id:
        return "错误：找不到该审查任务"

    return json.dumps(
        {
            "job_id": job.job_id,
            "status": job.status,
            "report_dir": job.report_dir,
            "error": job.error,
        },
        ensure_ascii=False,
    )