"""Phase A: documents 入库元数据 + ingestion_jobs 任务队列

Revision ID: 0001_phase_a
Revises:
Create Date: 2026-11-29

幂等迁移：新库（create_all 已建表）和旧库（手动 ALTER 过）都能执行。
document_chunks 不在本迁移范围内，父子块字段留到 Phase B。
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0001_phase_a"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _column_names(bind, table: str) -> set[str]:
    return {item["name"] for item in sa.inspect(bind).get_columns(table)}


def _index_names(bind, table: str) -> set[str]:
    return {item["name"] for item in sa.inspect(bind).get_indexes(table)}


def _check_names(bind, table: str) -> set[str]:
    return {item["name"] for item in sa.inspect(bind).get_check_constraints(table)}


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())

    if "documents" in tables:
        columns = _column_names(bind, "documents")
        additions = [
            sa.Column(
                "status",
                sa.String(16),
                nullable=False,
                server_default=sa.text("'pending'"),
            ),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("original_path", sa.String(1024), nullable=True),
            sa.Column("content_hash", sa.String(64), nullable=True),
            sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("parse_engine", sa.String(32), nullable=True),
            sa.Column("parse_version", sa.String(32), nullable=True),
            sa.Column("page_count", sa.Integer(), nullable=True),
            sa.Column("language", sa.String(16), nullable=True),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=True),
        ]
        for column in additions:
            if column.name not in columns:
                op.add_column("documents", column)

        indexes = _index_names(bind, "documents")
        if "ix_documents_status" not in indexes:
            op.create_index("ix_documents_status", "documents", ["status"])
        if "ix_documents_content_hash" not in indexes:
            op.create_index("ix_documents_content_hash", "documents", ["content_hash"])

        if "ck_documents_status" not in _check_names(bind, "documents"):
            op.create_check_constraint(
                "ck_documents_status",
                "documents",
                "status IN ('pending', 'parsing', 'chunking', 'indexing', 'ready', 'failed')",
            )

        # 老数据已经有 chunk，说明早就入库完成；标成 ready，避免前端一直显示 pending。
        op.execute(
            "UPDATE documents SET status='ready', "
            "ingested_at=COALESCE(ingested_at, created_at) "
            "WHERE chunk_count > 0 AND status='pending'"
        )

    if "ingestion_jobs" not in tables:
        op.create_table(
            "ingestion_jobs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "document_id",
                sa.Integer(),
                sa.ForeignKey("documents.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "status",
                sa.String(16),
                nullable=False,
                server_default=sa.text("'pending'"),
            ),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column(
                "max_attempts",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("3"),
            ),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("worker_id", sa.String(64), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(
                "status IN ('pending', 'running', 'succeeded', 'failed')",
                name="ck_ingestion_jobs_status",
            ),
        )
        op.create_index(
            "ix_ingestion_jobs_document_id", "ingestion_jobs", ["document_id"]
        )
        op.create_index(
            "ix_ingestion_jobs_active",
            "ingestion_jobs",
            ["status"],
            postgresql_where=sa.text("status IN ('pending', 'running')"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())

    if "ingestion_jobs" in tables:
        op.drop_table("ingestion_jobs")

    if "documents" in tables:
        indexes = _index_names(bind, "documents")
        if "ix_documents_status" in indexes:
            op.drop_index("ix_documents_status", table_name="documents")
        if "ix_documents_content_hash" in indexes:
            op.drop_index("ix_documents_content_hash", table_name="documents")
        if "ck_documents_status" in _check_names(bind, "documents"):
            op.drop_constraint("ck_documents_status", "documents", type_="check")

        columns = _column_names(bind, "documents")
        for name in (
            "ingested_at",
            "updated_at",
            "language",
            "page_count",
            "parse_version",
            "parse_engine",
            "version",
            "content_hash",
            "original_path",
            "error",
            "status",
        ):
            if name in columns:
                op.drop_column("documents", name)