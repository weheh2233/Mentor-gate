from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.embeddings import EMBED_DIMS


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # 管理员是 DB 层字段，不靠用户名白名单（开放注册下白名单可被抢注）。
    # server_default 保证裸 SQL 插入也有默认值，不只靠 ORM。
    is_admin: Mapped[bool] = mapped_column(
        default=False, server_default=text("false")
    )
    default_persona_id: Mapped[int | None] = mapped_column(
        ForeignKey("personas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )



class UserModelConfig(Base):
    """每个用户最多一组模型连接；不配置就使用服务器默认。Key 只存密文。"""

    __tablename__ = "user_model_configs"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    base_url: Mapped[str] = mapped_column(String(512))
    model_name: Mapped[str] = mapped_column(String(200))
    encrypted_api_key: Mapped[str] = mapped_column(Text)
    # 旧请求结束时只更新自己使用的版本，不能污染刚换的新 Key 的使用时间。
    revision: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserRepoConfig(Base):
    """账号绑定的本地代码仓库；与账号 1 对 1。"""

    __tablename__ = "user_repo_configs"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    # 服务端绝对路径，必须位于 AGENT_CODE_REPO_PARENT 下；全局唯一，避免两个账号绑同一仓库。
    repo_path: Mapped[str] = mapped_column(
        String(1024), nullable=False, unique=True
    )
    repo_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Conversation(Base):
    """会话元数据。title 在会话首次出现时固定，不随历史压缩漂移。

    历史压缩（SummarizationMiddleware）会把最早的用户消息移出 state，
    若按 state 现算标题，标题会漂移；因此标题单独落库、只写一次。
    thread_id 存的是带用户前缀的内部 id（见 api._config）。
    """

    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(255))
    persona_id: Mapped[int | None] = mapped_column(
        ForeignKey("personas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    persona_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 会话使用的角色快照。角色表后续修改或删除都不影响已有会话。
    persona_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    is_favorite: Mapped[bool] = mapped_column(
        default=False, server_default=text("false"), nullable=False
    )
    tags: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ConversationSearchTerm(Base):
    """每个标题分词一行，支持按用户隔离的倒排检索。"""

    __tablename__ = "conversation_search_terms"

    id: Mapped[int] = mapped_column(primary_key=True)
    thread_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.thread_id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    term: Mapped[str] = mapped_column(String(64))

    __table_args__ = (
        UniqueConstraint("thread_id", "term", name="uq_conversation_search_term"),
        Index("ix_conversation_search_owner_term", "owner_id", "term"),
    )


class Persona(Base):
    """Agent 角色定义。系统预设不可修改，用户角色仅本人可见。"""

    __tablename__ = "personas"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    role_definition: Mapped[str] = mapped_column(Text)
    tone: Mapped[str] = mapped_column(Text)
    style_rules: Mapped[str] = mapped_column(Text, default="")
    constraints: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    is_system: Mapped[bool] = mapped_column(
        default=False, server_default=text("false"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Document(Base):
    """一份上传文档的元数据。scope 决定可见范围：global 全员共享，private 仅 owner。"""

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(255))
    source: Mapped[str] = mapped_column(String(512))            # 原始文件名
    file_type: Mapped[str] = mapped_column(String(16))          # pdf/txt/md/docx/pptx
    scope: Mapped[str] = mapped_column(String(16), index=True)  # 'global' | 'private'
    # private 文档归属者；global 为 None。删用户时级联删其文档。
    owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)

    # --- 企业级入库元数据 ---
    # pending/parsing/chunking/indexing/ready/failed；上传后由 worker 推进。
    status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default=text("'pending'"), index=True
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 原始文件相对路径（RAG_DATA_DIR 下），重建索引/重解析都依赖它。
    original_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # 文件内容 sha256，用于幂等与 embedding 缓存。
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    parse_engine: Mapped[str | None] = mapped_column(String(32), nullable=True)
    parse_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    ingested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # passive_deletes=True：数据库外键已有 ON DELETE CASCADE，
    # 让 ORM 不要逐行再删一遍，避免 "expected to delete N rows" 的警告。
    chunks: Mapped[list["DocumentChunk"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True
    )
    jobs: Mapped[list["IngestionJob"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True
    )

    __table_args__ = (
        CheckConstraint("scope IN ('global', 'private')", name="ck_documents_scope"),
        # 约束 scope 与 owner 的对应关系：global 无主，private 必有主
        CheckConstraint(
            "(scope = 'global' AND owner_id IS NULL) OR "
            "(scope = 'private' AND owner_id IS NOT NULL)",
            name="ck_documents_scope_owner",
        ),
        CheckConstraint(
            "status IN ('pending', 'parsing', 'chunking', 'indexing', 'ready', 'failed')",
            name="ck_documents_status",
        ),
    )


class DocumentChunk(Base):
    """文档切分后的父子块。父块只做上下文扩展，子块才参与向量检索。

    scope/owner_id 反范式到这里，检索过滤时免 join。
    """

    __tablename__ = "document_chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    # 当前版本仍是"先切父块、再切子块"，父子块同表不同 kind。
    chunk_kind: Mapped[str] = mapped_column(
        String(8), default="child", server_default=text("'child'")
    )
    # 父块在本表内部编号；子块指向父块，父块删除时级联删子块。
    parent_chunk_id: Mapped[int | None] = mapped_column(
        ForeignKey("document_chunks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # 同一文档内按 kind 各自递增，避免父块/子块编号互相挤压。
    chunk_index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    # 父块不向量化，embedding 为 NULL；子块必须非空（由 indexer 保证）。
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBED_DIMS), nullable=True)
    # 标题路径，如 ["第2章 系统配置", "2.3 数据库"]；引用展示和 embedding 前缀都用它。
    heading_path: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    # 1-based 起始页；子块不跨页，父块可能跨页，结束页记在 meta.page_end。
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # jieba 分词结果，空格分隔；只给子块写，父块保持 NULL。
    search_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 生成列：search_text 变化时由 Postgres 自动同步。
    # 两参 to_tsvector(regconfig, text) 是 IMMUTABLE，才允许用于生成列；
    # 用 'simple' 是因为 jieba 已经切好词，不再做词典分词/词干化。
    search_tsv: Mapped[str | None] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('simple'::regconfig, coalesce(search_text, ''))",
            persisted=True,
        ),
        nullable=True,
    )
    # 从 Document 冗余下来：'global' | 'private'；private 时 owner_id 即用户 id
    scope: Mapped[str] = mapped_column(String(16))
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 扩展信息：parent_offset、table/code/formula 标记、page_end 等
    meta: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    document: Mapped[Document] = relationship(back_populates="chunks")

    __table_args__ = (
        # 父子块各自编号后，(document_id, chunk_kind, chunk_index) 才唯一。
        UniqueConstraint(
            "document_id", "chunk_kind", "chunk_index",
            name="uq_document_chunk_kind_index",
        ),
        CheckConstraint("chunk_kind IN ('parent', 'child')", name="ck_chunks_kind"),
        CheckConstraint("scope IN ('global', 'private')", name="ck_chunks_scope"),
        CheckConstraint(
            "(scope = 'global' AND owner_id IS NULL) OR "
            "(scope = 'private' AND owner_id IS NOT NULL)",
            name="ck_chunks_scope_owner",
        ),
        # HNSW：空表即可建、无需训练，适合当前规模。余弦距离索引。
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_chunks_scope_owner", "scope", "owner_id"),
        # lexical 检索走 tsvector 的 GIN 索引；dense 检索仍走上面的 HNSW。
        Index("ix_chunks_search_tsv_gin", "search_tsv", postgresql_using="gin"),
    )


class EmbeddingCache(Base):
    """按“向量化输入文本 + 模型”缓存 embedding，避免重复调用外部 API。

    key 是 sha256(model + "\\n" + embedding_input)，不是 chunk.content_hash：
    同一段正文挂在不同标题下，向量化输入不同，缓存也必须区分。
    """

    __tablename__ = "embedding_cache"

    text_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    model: Mapped[str] = mapped_column(String(64))
    dims: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBED_DIMS))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class IngestionJob(Base):
    """文档入库任务队列。worker 用 FOR UPDATE SKIP LOCKED 领取。"""

    __tablename__ = "ingestion_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    # pending/running/succeeded/failed
    status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default=text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default=text("3"))
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    document: Mapped[Document] = relationship(back_populates="jobs")

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed')",
            name="ck_ingestion_jobs_status",
        ),
        # 只给活跃状态建索引，claim 查询只关心 pending/running。
        Index(
            "ix_ingestion_jobs_active",
            "status",
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
    )


class ReviewJob(Base):
    """发布风险审查任务。

    状态机：pending -> running -> succeeded | failed | cancelled。
    worker 用 FOR UPDATE SKIP LOCKED 领取，heartbeat_at 用于 stale 回收。
    checkpoint_thread_id 固定为 review:{job_id}，与聊天 thread 隔离。
    """

    __tablename__ = "review_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    # 对外 id，由服务端生成；前端、报告目录、checkpoint thread 都用它。
    job_id: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )
    repo_path: Mapped[str] = mapped_column(String(1024))
    base: Mapped[str] = mapped_column(String(255))
    head: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default=text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default=text("3"))
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # worker 每完成一个节点更新一次；stale 回收看它，不看 started_at。
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    checkpoint_thread_id: Mapped[str] = mapped_column(String(255))
    report_dir: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 前端防重复提交；同一用户下唯一，空值不参与冲突。
    client_request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')",
            name="ck_review_jobs_status",
        ),
        UniqueConstraint("job_id", name="uq_review_jobs_job_id"),
        UniqueConstraint(
            "user_id", "client_request_id", name="uq_review_jobs_client_request"
        ),
        # claim 只关心活跃任务。
        Index(
            "ix_review_jobs_active",
            "status",
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
        # 幂等查询：同一用户 + 同一范围 + 活跃状态。
        Index("ix_review_jobs_lookup", "user_id", "base", "head", "status"),
        # 审查记录列表按用户 + 时间倒序。
        Index("ix_review_jobs_user_created", "user_id", "created_at"),
    )
