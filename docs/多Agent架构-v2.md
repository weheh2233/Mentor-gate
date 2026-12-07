# 多 Agent 架构 v2：双入口与双知识库

- 状态：设计已确认，按阶段实现
- 日期：2026-12-07
- 决策记录：`docs/ADR-003-双入口与双知识库.md`
- 当前执行计划：`docs/多Agent未来改造计划.md`
- 本文回答“怎么做”；ADR-003 回答“为什么”。

## 0. 范围

本文定义已确认的架构与接口契约，不包含实现。审查 v1 的图、节点和报告契约保持不变；
D2 起按本文实现入口、job 服务与 worker；RAG 改动从 D3 开始。

## 1. 总览

```text
前端新建会话
  ├─ mode=chat ─────► POST /chat/stream（现有）
  │                     └─ 主 agent：MCP / WebSearch / 记忆 / HITL
  │                        └─ 工具：git / docs / release_review / get_review_status
  │
  └─ mode=workflow ─► POST /release-review/stream（显式参数）
                        └─ review job：scope → diff_analyst ∥ doc_researcher
                                        → deterministic_checks → report_writer
                           job 独立持久化，后台 worker 执行

模糊需求（“我记得以前写过……”）
  mode=chat / Other ──► 主 agent 用 git 工具解析范围
                        ──► HITL 审批 ──► release_review tool ──► 同一个 job service

未来：
  release_review 注册为 MCP ──► 其他 Agent 可调用
  其他部门的工作流按同一契约注册 ──► 不断接工作流，不改聊天主链路
```

原则：

- **能力只实现一次，两种表面**：直接 workflow 和 chat tool 共用 job service；
- **内部 agent 不单独对外**：`diff_analyst` / `doc_researcher` 不暴露；
- **review 是独立 job**：不与 chat thread 混用，断线不影响后台执行；
- **逻辑 RouteNode 只存在于架构图**：运行时是两条独立路径，不做父图；
- **报告落库/列表是图外的事**：图只负责产出报告。

## 2. 入口与前端交互

### 2.1 模式选择

前端“新建会话”（`web/index.html:3127`）给出三个入口：

| 模式 | 行为 |
|---|---|
| `chat` | 维持现状：`resetConversationState()`（`web/index.html:3860`）后进入对话 |
| `workflow` | 不创建聊天会话；展示范围表单与进度列表；结束后提示“报告生成完毕” |
| `Other` | 切换为 chat，把自然语言描述发给主 agent，由 git 工具解析范围 |

v1 不做自动意图路由：显式范围走 workflow；模糊描述走 chat/Other。
两条路最终都落到同一个 `release_review` job service。

### 2.2 workflow 参数

- `repo`：默认取当前账号绑定仓库，服务端用
  `app/services/repo_config.py:61 resolve_user_repo(db, user_id)` 解析；
  请求可显式覆盖，但仍走 `validate_repo_path` 的白名单校验。
- `base`、`head`：由服务端 `GET /release-review/refs` 提供候选，前端表单支持：
  - 最近一次提交：`HEAD~1..HEAD`
  - 最近 N 次提交：`HEAD~N..HEAD`
  - 分支对比：`main..当前分支`
  - 最近 tag 到 HEAD
  - 高级：手填 SHA / 分支 / tag
- `Other`：前端切到 chat，主 agent 用 `git_log` / `git_log -S` / `git_show`
  找候选；不确定时反问用户，确认后再调 `release_review`。
- 前端只展示账号已绑定仓库；未绑定时提示先到 `/settings/repo` 绑定。
- **直接表单提交本身就是显式确认**，不再二次审批；主 agent 调 `release_review`
  必须经过 HITL 审批。

## 3. 工作流执行与 SSE 契约

### 3.1 端点

```text
POST /release-review/stream
Authorization: Bearer <JWT>
Content-Type: application/json

{
  "repo": "D:\\Pycharm\\Pycharm_Projects\\AI-bot",  // 可选
  "base": "909257e",
  "head": "ed398e9",
  "client_request_id": "web-uuid-..."                // 可选，防重复提交
}
```

配套只读/查询接口：

```text
GET  /release-review/refs?limit=20        # 分支 / tag / 最近提交
GET  /release-review/jobs                 # 当前用户的审查记录
GET  /release-review/jobs/{job_id}        # 状态 / 当前节点 / 报告路径
GET  /release-review/jobs/{job_id}/report # 下载 report.md
```

- 鉴权复用 `app/auth.py:get_current_user`；所有 job/report 接口按 `user_id` 校验；
- `job_id` 由**服务端**生成（UUID/ULID），不是前端 uuid；
- 创建 job 后固定 `thread_id = review:{job_id}`；
- D2 起写 `review_jobs` 并接 checkpointer，不再只落磁盘；
- `client_request_id` 只用于幂等，不进 `thread_id`。

### 3.2 事件格式

SSE `data:` 里统一放 JSON，node 级，不流 token：

```json
{"type":"started","job_id":"01J...","status":"pending"}
{"type":"progress","node":"queue","status":"waiting"}
{"type":"progress","node":"extract","status":"done"}
{"type":"progress","node":"scope","status":"done","data":{"checks":["config","api","migration","test","dependency"]}}
{"type":"progress","node":"diff_analyst","status":"done","data":{"status":"ok","tool_calls":3}}
{"type":"progress","node":"doc_researcher","status":"done","data":{"status":"ok","findings":6,"missing":1}}
{"type":"progress","node":"deterministic_checks","status":"done","data":{"results":{"config":"unknown","api":"pass"}}}
{"type":"progress","node":"report_writer","status":"done","data":{}}
{"type":"report","status":"done","data":{"job_id":"01J...","report_dir":"data/reviews/01J...","summary":"..."}}
{"type":"done","elapsed":12.3}
```

失败：

```json
{"type":"error","job_id":"01J...","detail":"仓库未绑定或路径不合法"}
```

- 并发达到上限时，job 停在 `pending`，先发 `queue/waiting`；
- 事件与 `ReviewState.timeline`（`app/review/workflow/state.py:45`）一一对应：节点返回的
  timeline 条目就是 `data` 的摘要来源；`tool_trace` 不进事件，只留在报告 JSON；
- 进度事件不持久化；断线重连只查 job 状态，不重放历史事件。

### 3.3 执行流程

1. **参数校验**：`resolve_user_repo` + `git rev-parse --verify base/head`；
   `base != head`；diff 非空；失败则返回结构化错误，不建 job；
2. **建 job**：生成 `job_id`，写 `review_jobs(status=pending)`，
   固定 `thread_id = review:{job_id}`；
3. **worker 领取**：`FOR UPDATE SKIP LOCKED` → `running`；并发已满则保持 `pending`，
   SSE 发 `queue/waiting`；
4. `extract_change_facts`（`app/review/diff/extractor.py`）提取 diff 事实；
5. `build_review_graph(...)`（`app/review/workflow/graph.py:30`）编译（带 checkpointer）后
   `astream(input_or_none, config with thread_id, stream_mode=["updates","custom"])`；
   - 有 checkpoint 且 `state.next` 非空 → `input=None` 续跑；
   - 否则传完整 input；
6. 每个 `{node: update}` 映射成一条 `progress`；
7. `report_writer` 更新到达后，把 `report.md` / `report.json` / `change_facts.json`
   写到 `data/reviews/{job_id}/`（临时文件 + rename，保证幂等）；
8. job 置 `succeeded`，发 `report` 与 `done`；
9. 失败：`attempts < 3` 退回 `pending`，否则 `failed`，发 `error`。

主 agent 调 `release_review` 时，第 2 步发生在 HITL 审批通过之后；
审批拒绝则不建 job。直接表单提交本身就是显式确认，不再二次审批。

### 3.4 实现要点

- **worker**：进程内有界 worker，`REVIEW_MAX_CONCURRENCY=2`；DB claim 用
  `FOR UPDATE SKIP LOCKED`（参考 `app/rag/jobs.py:52`）；启动/定时回收 stale，
  用 `heartbeat_at` 判断而不是只看 `started_at`；v1 锁死单 uvicorn 进程。
- **断线**：客户端断开只关闭 SSE 订阅，不取消 job；后台继续执行。
  v1 不重放历史事件，重连只查 `review_jobs` 状态和最后节点。
- **续跑**：`aget_state(config)` 判断 `state.next`；有断点传 `None`，
  无断点传完整 input；`attempts >= 3` 进 failed，不再无限重试。
- **幂等**：`client_request_id` 按用户唯一；同一 `(user_id, repo, base, head)`
  有活跃 job 时直接返回已有 `job_id`。
- **节点是同步函数**：`astream` 会在线程池里执行节点；不要在节点里再开事件循环。
- **保活**：单个节点（尤其两个 agent）可能超过 15 秒。沿用聊天流的
  producer/consumer 模式（`app/services/chat_stream_service.py:35 produce`、
  `:138 stream_events`）：后台任务把事件放入队列，SSE 循环 15 秒超时发
  `: keepalive`。
- **事件映射做成纯函数**：`update_to_event(node, update) -> dict`，便于单测；
  不把 SSE 格式写进节点。
- **失败边界**：
  - 仓库/参数错误：`error` 事件，不产生 job 或报告；
  - 节点内部失败：节点已有降级（`app/review/agents/analyst.py:165`、
    `app/review/agents/doc_researcher.py`），报告照常生成并在“未覆盖项”标注；
  - 图整体异常：`error` 事件，不输出半成品报告（计划 §7.2）。

### 3.5 报告、job_id 与 review_jobs

- `job_id`：服务端生成的 UUID/ULID；报告目录 `data/reviews/{job_id}/`；
- `thread_id = review:{job_id}`，与聊天 thread 完全隔离；
- **D2 起 `review_jobs` 入库**（迁移 `0005`，只对 `ai_bot`）：

```text
review_jobs
  id                     bigserial PK
  job_id                 varchar unique
  user_id                FK users
  repo_path              varchar
  base / head            varchar
  status                 pending|running|succeeded|failed|cancelled
  attempts               int
  max_attempts           int default 3
  worker_id              varchar nullable
  heartbeat_at           timestamptz nullable
  checkpoint_thread_id   varchar
  report_dir             varchar nullable
  error                  text nullable
  client_request_id      varchar nullable
  created_at / started_at / finished_at
```

- 唯一约束建议：`(user_id, client_request_id)`；查询活跃 job 用
  `(user_id, repo_path, base, head, status in ('pending','running'))`；
- 报告文件：`report.md`、`report.json`、`change_facts.json`；PG 不存正文，
  只存 `report_dir`；
- 列表/导出：`GET /release-review/jobs`、`GET .../{job_id}/report`；
- 保留策略：报告与 checkpoint 默认 30 天，提供删除 job 接口；
- CLI 仍是同一 job service 的调用方；本地快速跑可加 `--ephemeral` 不写
  `review_jobs`。

## 4. 能力分层与 MCP 演进

### 4.1 能力表

| 能力 | 当前实现 | 表面 |
|---|---|---|
| `release_review` | 审查图（`app/review/workflow/graph.py`） | 直接 workflow；chat tool（HITL） |
| `get_review_status` | `review_jobs` 查询 | chat tool |
| 代码读取 / git diff / git log / git show | `app/review/agents/tools.py` + 新增 | 审查 `diff_analyst`；chat tools |
| 文档检索（workflow_docs） | `app/rag/retrieval.py:265 search_knowledge` | 审查 `doc_researcher` |
| 文档检索（chat_kb） | 未来 Milvus 链路 | chat tool |
| WebSearch / 时间 / 记忆 | `app/tools/*`、`app/mcp/client.py` | chat Agent |

### 4.2 工具契约

暴露给聊天 Agent 的只有两个审查相关能力：

```text
release_review(repo: str | None, base: str, head: str, client_request_id: str | None)
  -> {job_id, status}          # fire-and-return，不阻塞等报告

get_review_status(job_id: str)
  -> {status, current_node, report_dir}
```

- `release_review` **不阻塞**：创建 job 后立即返回；报告完成后由前端订阅
  job 的进度/查询接口获取；
- **严格校验**：tool 描述要求用户显式要求审查；服务端再校验
  `resolve_user_repo`、`git rev-parse --verify`、`base != head`、diff 非空；
- **HITL 审批**：`release_review` 加入 `HumanInTheLoopMiddleware.interrupt_on`，
  用户确认后才 `create_job`；拒绝不建 job；
- 用户身份从运行时上下文取（参考 `app/tools/rag_tools.py:16` 的
  `runtime.context.user_id`），**不放进模型可见参数**；
- 进度通过 `runtime.stream_writer(event)` 发 custom 事件，父聊天流用
  `stream_mode=["messages","custom"]` 转发；
- 不暴露 `diff_analyst` / `doc_researcher`，避免“审查有两个入口”。

### 4.3 工作流注册表（占位，不实现）

为“其他部门接工作流”预留统一形状：

```text
WorkflowSpec = {
  workflow_id: str,
  params_schema: JSON Schema,
  progress_event_schema: JSON Schema,
  artifact_schema: JSON Schema,
}
```

v1 只有 `release_review` 一个注册项；`workflow_id + 参数 + 进度事件 + 制品`
的契约一旦稳定，新增工作流不需要改聊天主链路。

## 5. 双知识库与检索接口

### 5.1 语料表

| 语料 | 存储 | 用途 | 切分 | 检索 | 权限 |
|---|---|---|---|---|---|
| `workflow_docs` | PG `documents` / `document_chunks` | 审查 | 现有父子块 | 现有 hybrid + rerank | 现状（global/private） |
| `chat_kb` | 父块 PG、子块 Milvus | 聊天 | 父子分块（复用 chunker） | Milvus dense + BM25/sparse → RRF → rerank | private / department |

`workflow_docs` 表结构不动；聊天切换到 `chat_kb` 后，旧表只允许审查链路访问。

### 5.2 chat_kb 表设计（草案）

PG：

```text
chat_documents
  id, owner_id, visibility('private'|'department'),
  dept_id(nullable, 预留), tenant_id(nullable, 预留),
  title, source, file_type, status, content_hash,
  created_at, updated_at

chat_parent_chunks
  id, document_id, chunk_index, content, heading_path,
  page, page_end, token_count, meta,
  visibility, owner_id, dept_id   -- 反范式，父块回查时二次校验
```

Milvus collection `chat_child_chunks`：

```text
child_id (PK, 稳定字符串，引用 id), document_id, parent_id,
embedding (dense), search_text / sparse_vector,
page, heading_path, visibility, owner_id, dept_id, tenant_id
```

- 完整正文留在 PG；Milvus 只存检索所需字段与定位字段；
- 子块 id 一旦生成不再变化，引用与前端定位都用它；
- 删除按 `document_id` 批量删 Milvus 子块；以 PG 为事实源做对账。

### 5.3 统一检索接口

```text
search(query, *, corpus, principal, db) -> list[RetrievedBlock]

RetrievedBlock = {
  document_id, chunk_id, parent_id, title,
  heading_path, page, page_end, content,
  score, source, visibility,
}
```

- `workflow_docs`：转调现有 `search_knowledge`；
- `chat_kb`：Milvus dense + BM25/sparse → RRF → `app/rag/reranker.py` →
  按 `parent_id` 分组 → 回查 PG 父块 → 沿用
  `TOKEN_BUDGET=3500` / `MAX_PARENTS=5`（`app/rag/retrieval.py:41-42`）。
- 实现位置建议：`app/rag/service.py`（未来），不要在 router 里拼检索逻辑。

### 5.4 引用契约

```text
Citation = {
  citation_id: "kb:<child_id>" | "doc:<evidence_id>",
  document_id, chunk_id, title,
  heading_path, page, page_end,
}
```

- 前端、报告、API 用同一组字段名；
- 现有审查证据卡（`app/review/types.py:174 EvidenceCard`）有 `document_id`、
  `heading_path`、`page`，**没有 `chunk_id`**；`chat_kb` 落地时补上，两套引用
  在报告层统一。

### 5.5 入库、删除与一致性

- **Milvus 形态**：D3 使用 Milvus 2.5+ standalone（Docker）；先验证 sparse/BM25
  是否可用，不可用则退化为 dense + rerank，不阻塞检索链路；
- **入库**：独立离线 pipeline，复用现有 parser / chunker / embedding；父块写 PG、
  子块写 Milvus；按 `content_hash` 幂等；
- **删除**：以 PG 为事实源，按 `document_id` 批量删 Milvus 子块；删除失败进入
  对账任务，不让 PG/ Milvus 长期分叉；
- **对账**：定期扫描 PG 已删文档与 Milvus 残留子块；v1 可先提供手动脚本；
- **降级**：Milvus 不可用时聊天检索明确报“知识库不可用”，不静默返回空结果；
- **迁移**：chat 资料从零重建；`workflow_docs` 的表和数据不动。

## 6. 单部门权限模型

- `Principal = {user_id, dept_id?}`；
- 可见性：
  - `private`：仅 `owner_id == user_id`；
  - `department`：同部门可读；`dept_id` 未启用时等价于“单部门全员可读”。
- 查询时先在应用层算可读条件，再下推为 Milvus 标量过滤：
  `owner_id == user_id OR (visibility == "department" AND dept_id == principal.dept_id)`；
- 父块回查 PG 时再校验一次（沿用 `app/rag/retrieval.py:52` 的防御思路）；
- **不做片段级权限**；子块继承文档 ACL 字段，为以后升级留路；
- 组织架构联动不在本轮范围；未来调岗只改 `dept_id` 元数据，不重新嵌入。

## 7. 分阶段路线与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| D1（本轮） | 本文与 ADR-003 | 文档可执行、引用与代码一致 |
| D2 | `review_jobs`（迁移 `0005`）+ job service + 进程内 worker（并发 2）+ checkpointer + `/release-review/stream` + refs 接口 + `release_review` tool（严格校验 + HITL）+ `get_review_status` | chat 行为不变；workflow 收到 node 级事件；非法参数不建 job；断线 job 继续；并发超限排队；失败自动续跑 |
| D3 | `chat_kb` schema + Milvus 最小链路 | 上传→父块 PG、子块 Milvus；检索返回 `chunk_id + parent`；private/department 过滤生效 |
| D4 | 审查记录列表 / 导出 / 保留策略 | 前端能看到历史报告并按时间排序；30 天保留与删除接口 |
| D5 | MCP 化 + 工作流注册表 | 其他 Agent 能调用 `release_review`，进度事件与 D2 一致 |

D2 的测试清单：

- `update_to_event` 纯函数：queue / extract / scope / analyst / doc_researcher /
  checks / report；
- job 生命周期：pending → running → succeeded / failed / cancelled；
- SSE 端点：事件顺序、`report` 事件、保活；
- HITL：拒绝 `release_review` 不建 job；批准后才建；
- 断线：客户端断开后 job 继续，重连可查状态；
- 并发：第 3 个 job 停在 pending，不重复领取；
- 续跑：模拟节点失败，重启 worker 后从 checkpoint 继续；
- 非法仓库/ref、`base == head`、空 diff：返回错误且不写报告；
- 现有审查 124 条测试与聊天流测试不回归。

## 8. 非目标

- 企业级 RBAC、片段级权限、组织架构联动、跨部门共享；
- 自动意图路由与跨入口串联（Other 是用户显式选择，不是自动路由）；
- MCP 实现（只定契约，D5 再做）；
- 审查 risk / verifier 改造；
- 本文不包含代码；D2 才写代码，并包含 `review_jobs` 迁移 `0005`。

## 9. 决策账本（2026-12-07）

| # | 决策 | 结论 |
|---|---|---|
| 1 | 架构形态 | 主 agent 做 orchestrator；能力做成 tools；review 是确定性 workflow tool；运行时两条独立路径，不做父图 |
| 2 | 直接模式 | 显式范围直连 job API；`Other` 切 chat，由主 agent 解析 |
| 3 | 部署 | 本地单机 B/S；仓库必须在服务端可访问 |
| 4 | id | `job_id` 服务端生成 UUID；`thread_id = review:{job_id}`；前端 uuid 只用于幂等 |
| 5 | 持久化 | `review_jobs` 提前到 D2，迁移 `0005` 只跑 `ai_bot` |
| 6 | worker | 进程内有界 worker，`REVIEW_MAX_CONCURRENCY=2`，DB claim + heartbeat + stale 回收 |
| 7 | 续跑 | 自动续跑；`state.next` 非空传 `None`，否则完整 input；最多 3 次 |
| 8 | 断线 | 只关闭 SSE 订阅，job 继续；不重放历史事件，重连查状态 |
| 9 | 幂等 | `client_request_id` 按用户唯一；同参数活跃 job 直接复用 |
| 10 | 工具严格性 | tool 描述约束 + 服务端参数校验 + HITL 审批；直接表单提交不二次审批 |
| 11 | 工具语义 | `release_review` fire-and-return；另设 `get_review_status` 只读查询 |
| 12 | 范围输入 | `GET /release-review/refs` 提供预设 + 手填 + `Other` 自然语言 |
| 13 | 历史 | 独立“审查记录”列表，不和聊天历史混排 |
| 14 | 报告 | `report.md` + `report.json`；保留 30 天，提供删除 job 接口 |
| 15 | 聊天工具 | `git_log`、`git_show`、`git_diff`、`read_repo_file`、`search_docs`、`release_review`、`get_review_status` |
| 16 | 仓库解析 | 所有 chat 工具走 `resolve_user_repo`，不再回落到全局仓库根 |
| 17 | workflow_docs | 保留现有 PG 表与检索，不改 |
| 18 | chat_kb | Milvus 2.5+ standalone；父块 PG、子块 Milvus；`child_id` 作为引用 id |
| 19 | ACL | `private` + `department`，文档级；`dept_id`/`tenant_id` 预留不启用 |
| 20 | 入库 | 独立离线 pipeline，复用 parser/chunker；PG 为事实源；删除按 `document_id`，定期对账 |
| 21 | 检索降级 | Milvus sparse/BM25 不可用则 dense + rerank；Milvus 不可用明确报错，不静默空结果 |
| 22 | 安全 | job/report 按 `user_id` 校验；仓库白名单；用户级频率限制 |
| 23 | CLI | 同一 job service 的调用方；`--ephemeral` 可选不写库 |
| 24 | MCP | D5 再实现；D2~D4 只保留契约 |

### 9.1 剩余技术验证

1. Milvus 2.5+ standalone 的 sparse/BM25 在当前版本是否可用；
2. embedding 模型与维度如何与现有 `EMBED_DIMS` 对齐（沿用同一模型/维度）；
3. `chat_kb` 是否完全复用现有父子 chunker 参数，先复用、不另调；
4. 前端“审查记录”详情页形态（列表 + 报告下载先做，内联预览后加）；
5. `review_jobs` 迁移 `0005` 在 `ai_bot` 上的执行与回滚步骤。