"""Phase B: document_chunks 扩展为父子块结构

Revision ID: 0002_phase_b
Revises: 0001_phase_a
Create Date: 2026-12-01

内容：
- 新增 chunk_kind / parent_chunk_id / heading_path / page / token_count / content_hash；
- embedding 改为可空（父块不向量化）；
- 唯一约束从 (document_id, chunk_index) 改为 (document_id, chunk_kind, chunk_index)。

search_text / tsvector 留给 Phase C 的 indexer 迁移。
老数据全部按 chunk_kind='child' 回填（服务端默认值自动完成）。
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from app.embeddings import EMBED_DIMS

revision: str = "0002_phase_b"
down_revision: str | None = "0001_phase_a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(bind, table: str) -> dict[str, dict]:
    return {item["name"]: item for item in sa.inspect(bind).get_columns(table)}


def _index_names(bind, table: str) -> set[str]:
    return {item["name"] for item in sa.inspect(bind).get_indexes(table)}


def _unique_names(bind, table: str) -> set[str]:
    return {item["name"] for item in sa.inspect(bind).get_unique_constraints(table)}


def _check_names(bind, table: str) -> set[str]:
    return {item["name"] for item in sa.inspect(bind).get_check_constraints(table)}


def _has_fk(bind, table: str, column: str) -> bool:
    return any(
        fk["constrained_columns"] == [column]
        for fk in sa.inspect(bind).get_foreign_keys(table)
    )


def upgrade() -> None:
    bind = op.get_bind()
    if "document_chunks" not in set(sa.inspect(bind).get_table_names()):
        return

    columns = _columns(bind, "document_chunks")
    additions = [
        sa.Column(
            "chunk_kind",
            sa.String(8),
            nullable=False,
            server_default=sa.text("'child'"),
        ),
        sa.Column("parent_chunk_id", sa.Integer(), nullable=True),
        sa.Column("heading_path", postgresql.JSONB(), nullable=True),
        sa.Column("page", sa.Integer(), nullable=True),
        sa.Column("token_count", sa.Integer(), nullable=True),
        sa.Column("content_hash", sa.String(64), nullable=True),
    ]
    for column in additions:
        if column.name not in columns:
            op.add_column("document_chunks", column)

    # 父块不走向量化，embedding 必须允许 NULL。
    if not columns.get("embedding", {}).get("nullable", True):
        op.alter_column(
            "document_chunks",
            "embedding",
            existing_type=Vector(EMBED_DIMS),
            nullable=True,
        )

    # 自引用外键：删父块级联删子块。
    if not _has_fk(bind, "document_chunks", "parent_chunk_id"):
        op.create_foreign_key(
            "fk_document_chunks_parent_chunk_id",
            "document_chunks",
            "document_chunks",
            ["parent_chunk_id"],
            ["id"],
            ondelete="CASCADE",
        )

    indexes = _index_names(bind, "document_chunks")
    if "ix_document_chunks_parent_chunk_id" not in indexes:
        op.create_index(
            "ix_document_chunks_parent_chunk_id",
            "document_chunks",
            ["parent_chunk_id"],
        )

    uniques = _unique_names(bind, "document_chunks")
    if "uq_document_chunk_index" in uniques:
        op.drop_constraint(
            "uq_document_chunk_index", "document_chunks", type_="unique"
        )
    if "uq_document_chunk_kind_index" not in uniques:
        op.create_unique_constraint(
            "uq_document_chunk_kind_index",
            "document_chunks",
            ["document_id", "chunk_kind", "chunk_index"],
        )

    if "ck_chunks_kind" not in _check_names(bind, "document_chunks"):
        op.create_check_constraint(
            "ck_chunks_kind",
            "document_chunks",
            "chunk_kind IN ('parent', 'child')",
        )


def downgrade() -> None:
    """回滚到单层 chunk。

    注意：如果库里已有父块（embedding 为 NULL），把 embedding 改回 NOT NULL 会失败；
    回滚前应先清掉 chunk_kind='parent' 的数据。
    """
    bind = op.get_bind()
    if "document_chunks" not in set(sa.inspect(bind).get_table_names()):
        return

    if "ck_chunks_kind" in _check_names(bind, "document_chunks"):
        op.drop_constraint("ck_chunks_kind", "document_chunks", type_="check")

    uniques = _unique_names(bind, "document_chunks")
    if "uq_document_chunk_kind_index" in uniques:
        op.drop_constraint(
            "uq_document_chunk_kind_index", "document_chunks", type_="unique"
        )
    if "uq_document_chunk_index" not in uniques:
        op.create_unique_constraint(
            "uq_document_chunk_index",
            "document_chunks",
            ["document_id", "chunk_index"],
        )

    if "ix_document_chunks_parent_chunk_id" in _index_names(bind, "document_chunks"):
        op.drop_index(
            "ix_document_chunks_parent_chunk_id", table_name="document_chunks"
        )
    if _has_fk(bind, "document_chunks", "parent_chunk_id"):
        op.drop_constraint(
            "fk_document_chunks_parent_chunk_id",
            "document_chunks",
            type_="foreignkey",
        )

    op.alter_column(
        "document_chunks",
        "embedding",
        existing_type=Vector(EMBED_DIMS),
        nullable=False,
    )

    columns = _columns(bind, "document_chunks")
    for name in ("content_hash", "token_count", "page", "heading_path",
                 "parent_chunk_id", "chunk_kind"):
        if name in columns:
            op.drop_column("document_chunks", name)