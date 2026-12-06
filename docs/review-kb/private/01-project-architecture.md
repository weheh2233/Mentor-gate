# AI-bot 项目架构说明

## 项目定位

AI-bot 有两块能力：

1. 学习场景的聊天助手：LangGraph Agent + 记忆 + RAG + SSE + HITL；
2. 发布风险审查报告生成器：输入仓库 + base/head + 文档库，输出带证据的 Markdown/JSON 报告。

两块共用 Postgres、RAG 入库链路和模型配置，但审查模块在 `app/review/` 内独立演进，不改聊天主链路。

## 后端模块

```text
app/
├── api.py          FastAPI 装配入口：lifespan、路由注册、连接池
├── agents/         聊天 Agent、CodeScout、只读代码工具、状态与路由
├── rag/            文档解析、父子块、embedding、混合检索、rerank、worker
├── routers/        HTTP 接口：auth/documents/settings/personas/conversations/chat
├── services/       业务逻辑：角色、会话、聊天、流式
├── memory/         LangGraph Checkpointer 短期记忆 + 长期记忆 Store
├── runtime/        流式生成任务、暂停/恢复/取消
├── tools/          Agent 工具：时间、记忆、RAG、联网
├── review/         发布风险审查：diff 提取、检查、两个 agent、报告
└── models.py       SQLAlchemy 模型
```

## 数据模型

| 表 | 用途 |
|---|---|
| `users` | 账号、JWT 相关字段 |
| `user_model_configs` | 用户个人模型连接（加密 Key） |
| `conversations` / `conversation_search_terms` | 会话与搜索词 |
| `personas` | 角色设定 |
| `documents` | 文档元数据、scope/owner、入库状态 |
| `document_chunks` | 父子块、embedding、heading_path/page、search_text/search_tsv |
| `embedding_cache` | embedding 去重缓存 |
| `ingestion_jobs` | 异步入库任务队列 |

LangGraph 的 checkpointer/store 表由 `langgraph-checkpoint-postgres` 管理。

## 聊天链路

JWT 鉴权 → 绑定 thread_id → 从 Checkpointer 恢复会话 → 注入核心记忆 → 模型按需调用时间/记忆/RAG/联网工具 → 有副作用操作触发 HITL → SSE 流式返回并持久化。

## RAG 入库链路

上传接口（202）→ 原始文件落盘 → `ingestion_jobs` → worker → MinerU/本地解析 → 父子块 → 只给子块 embedding → 落库。检索为 dense + lexical → RRF → rerank → 父块扩展。

## 审查链路

```text
scope（确定性：决定检查项）
  ├─► diff_analyst（agent：git_diff/read_repo_file → 变更摘要）
  └─► doc_researcher（agent：search_docs 循环改写 → 证据卡）
        （并行）
  ▼
deterministic_checks（代码事实 + 文档覆盖 → pass/fail/unknown）
  ▼
report_writer（Markdown + JSON，含未覆盖项与执行轨迹）
```

设计原则：确定性事实层在前；两个专家信息来源异质、并行、独立；证据必须可追溯；单点失败降级但不伪造。

## 外部服务

- DeepSeek：聊天与 agent 模型（OpenAI 兼容协议）；
- DashScope：embedding 与 rerank；
- MinerU：PDF/图片解析（常驻 127.0.0.1:8001）；
- MCP：可选外部工具，加载失败不阻塞启动。