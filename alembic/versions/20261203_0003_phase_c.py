"""Phase C: lexical 检索列 + embedding 缓存

Revision ID: 0003_phase_c
Revises: 0002_phase_b
Create Date: 2026-12-03

内容：
- document_chunks.search_text：jieba 分词结果，应用层写入；
- document_chunks.search_tsv：由 search_text 生成的 tsvector 列；
- GIN 索引：lexical 检索；
- embedding_cache 表：按“向量化输入 + 模型”缓存 embedding。

只对 ai_bot 执行；不要对 ai_bot_demo 跑本迁移。
旧数据的 search_text 为 NULL，由 `python -m app.rag.reindex --all --mode search-text` 回填。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

from alembic import op
from app.embeddings import EMBED_DIMS

revision: str = "0003_phase_c"
down_revision: str | None = "0002_phase_b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _table_names(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _column_names(bind, table: str) -> set[str]:
    return {item["name"] for item in sa.inspect(bind).get_columns(table)}


def _index_names(bind, table: str) -> set[str]:
    return {item["name"] for item in sa.inspect(bind).get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if "document_chunks" not in _table_names(bind):
        return

    columns = _column_names(bind, "document_chunks")

    if "search_text" not in columns:
        op.add_column(
            "document_chunks",
            sa.Column("search_text", sa.Text(), nullable=True),
        )

    # 生成列：表达式必须是 IMMUTABLE。两参 to_tsvector(regconfig, text) 满足；
    # 使用 'simple' 是因为 jieba 已在应用层完成中文切词。
    if "search_tsv" not in columns:
        op.execute(
            """
            ALTER TABLE document_chunks
            ADD COLUMN search_tsv tsvector
            GENERATED ALWAYS AS (
                to_tsvector('simple'::regconfig, coalesce(search_text, ''))
            ) STORED
            """
        )

    if "ix_chunks_search_tsv_gin" not in _index_names(bind, "document_chunks"):
        op.execute(
            """
            CREATE INDEX ix_chunks_search_tsv_gin
            ON document_chunks USING gin (search_tsv)
            """
        )

    if "embedding_cache" not in _table_names(bind):
        op.create_table(
            "embedding_cache",
            sa.Column("text_hash", sa.String(64), primary_key=True),
            sa.Column("model", sa.String(64), nullable=False),
            sa.Column("dims", sa.Integer(), nullable=False),
            sa.Column("embedding", Vector(EMBED_DIMS), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if "document_chunks" not in _table_names(bind):
        return

    if "ix_chunks_search_tsv_gin" in _index_names(bind, "document_chunks"):
        op.drop_index(
            "ix_chunks_search_tsv_gin", table_name="document_chunks"
        )

    columns = _column_names(bind, "document_chunks")
    # 先删生成列，再删它依赖的 search_text。
    if "search_tsv" in columns:
        op.drop_column("document_chunks", "search_tsv")
    if "search_text" in columns:
        op.drop_column("document_chunks", "search_text")

    if "embedding_cache" in _table_names(bind):
        op.drop_table("embedding_cache")