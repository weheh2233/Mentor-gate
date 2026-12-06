"""add user_repo_configs

Revision ID: 0004_user_repo_config
Revises: 0003_phase_c
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0004_user_repo_config"
down_revision: str | None = "0003_phase_c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "user_repo_configs" in set(sa.inspect(bind).get_table_names()):
        return

    op.create_table(
        "user_repo_configs",
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("repo_path", sa.String(1024), nullable=False),
        sa.Column("repo_name", sa.String(200), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("repo_path", name="uq_user_repo_config_repo_path"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if "user_repo_configs" in set(sa.inspect(bind).get_table_names()):
        op.drop_table("user_repo_configs")