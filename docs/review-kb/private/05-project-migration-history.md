# AI-bot 数据库迁移历史与回滚

当前 head：`0003_phase_c`（`alembic/versions/`）。

## 0001_phase_a

文件：`20261129_0001_phase_a.py`，`down_revision = None`。

- `documents` 增加入库字段：`status`、`error`、`original_path`、`content_hash`、`version`、`parse_engine`、`parse_version`、`page_count`、`language`、`updated_at`、`ingested_at`；
- 新增索引：`ix_documents_status`、`ix_documents_content_hash`；
- 新增约束：`ck_documents_status`（pending/parsing/chunking/indexing/ready/failed）；
- 历史数据回填：已有 chunk 的文档标为 `ready`；
- 新建 `ingestion_jobs`：状态、重试次数、worker_id、时间戳与活跃任务索引。

回滚：删除 `ingestion_jobs`，移除上述 `documents` 字段与索引/约束。回滚会丢失入库状态与任务历史。

## 0002_phase_b

文件：`20261201_0002_phase_b.py`，依赖 `0001_phase_a`。

- `document_chunks` 增加：`chunk_kind`（parent/child）、`parent_chunk_id`、`heading_path`（JSONB）、`page`、`token_count`、`content_hash`；
- `embedding` 改为可空（父块不向量化）；
- 自引用外键 `fk_document_chunks_parent_chunk_id`，删除父块级联删除子块；
- 唯一约束从 `(document_id, chunk_index)` 改为 `(document_id, chunk_kind, chunk_index)`；
- 新增 `ck_chunks_kind` 等约束与父子索引。

回滚：移除父子字段、外键、索引，恢复 embedding 非空与旧唯一约束。父块数据与 embedding 为空的行会受影响。

## 0003_phase_c

文件：`20261203_0003_phase_c.py`，依赖 `0002_phase_b`。

- `document_chunks` 增加 `search_text`（jieba 分词后的文本）；
- 增加生成列 `search_tsv`：
  `to_tsvector('simple', coalesce(search_text, ''))`；
- 新增 GIN 索引 `ix_chunks_search_tsv_gin`；
- 新建 `embedding_cache`：`text_hash` 主键、`model`、`dims`、`embedding`、`created_at`。

回滚：先删 GIN 索引，再删 `search_tsv`、`search_text`，最后删 `embedding_cache`。回滚会导致 lexical 检索失效，需要重新回填。

## 迁移操作要求

- 只对 `ai_bot` 执行新迁移，**不要对 `ai_bot_demo` 执行**；
- 迁移前备份；
- 新增迁移必须提供可执行 `downgrade`，不可逆时在 PR 中说明；
- 大表加索引评估锁表风险，优先 `CONCURRENTLY` 或维护窗口；
- 迁移文件中的 revision 链必须连续：`0001 -> 0002 -> 0003`。

## 发布顺序

- 新增可空列/表：先迁移，后代码；
- 删除列/重命名：先停用代码，再迁移；
- 历史数据回填（如 `search_text`）：走 `app.rag.reindex`，不要写进迁移长事务。

## 回滚命令

```powershell
.\.venv\Scripts\python.exe -m alembic current
.\.venv\Scripts\python.exe -m alembic downgrade -1
```