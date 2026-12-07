"""add review_jobs

Revision ID: 0005_review_jobs
Revises: 0004_user_repo_config
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import context, op

revision: str = "0005_review_jobs"
down_revision: str | None = "0004_user_repo_config"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 离线 --sql 模式没有真实 bind，inspect 会失败；只有在线模式才做幂等检查。
    if not context.is_offline_mode():
        bind = op.get_bind()
        if "review_jobs" in set(sa.inspect(bind).get_table_names()):
            return

    op.create_table(
        "review_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("job_id", sa.String(64), nullable=False),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("repo_path", sa.String(1024), nullable=False),
        sa.Column("base", sa.String(255), nullable=False),
        sa.Column("head", sa.String(255), nullable=False),
        sa.Column(
            "status",
            sa.String(16),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column(
            "attempts", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "max_attempts", sa.Integer(), server_default=sa.text("3"), nullable=False
        ),
        sa.Column("worker_id", sa.String(128), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checkpoint_thread_id", sa.String(255), nullable=False),
        sa.Column("report_dir", sa.String(1024), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("client_request_id", sa.String(128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')",
            name="ck_review_jobs_status",
        ),
        sa.UniqueConstraint("job_id", name="uq_review_jobs_job_id"),
        sa.UniqueConstraint(
            "user_id", "client_request_id", name="uq_review_jobs_client_request"
        ),
    )

    # claim 只关心活跃任务。
    op.create_index(
        "ix_review_jobs_active",
        "review_jobs",
        ["status"],
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )
    # 幂等查询：同一用户 + 同一范围 + 活跃状态。
    op.create_index(
        "ix_review_jobs_lookup",
        "review_jobs",
        ["user_id", "base", "head", "status"],
    )
    # 审查记录列表按用户 + 时间倒序。
    op.create_index(
        "ix_review_jobs_user_created",
        "review_jobs",
        ["user_id", "created_at"],
    )


def downgrade() -> None:
    if not context.is_offline_mode():
        bind = op.get_bind()
        if "review_jobs" not in set(sa.inspect(bind).get_table_names()):
            return
    op.drop_table("review_jobs")