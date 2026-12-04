# 多 Agent 协同改造计划（详细执行说明）

> 本文是给后续接手的开发者或 AI agent 看的执行说明书，描述「做什么、为什么、验收标准」，不提供可直接粘贴的代码。真正实现时按阶段推进，每阶段独立可运行、可验证。
>
> 配套文档：《架构演进升级计划.md》是本文的补充，提出五条“结构性加深”方向（可观测性、三层评估、能力边界、学习进度记忆、元控制）。**本文第十节给出其中哪些采纳、落在哪个 Phase、如何验收**；两者冲突时以本文第十节为准。
> 数据接入与切块细节以项目根目录 `RAG父子块设计.md` 为准；本文 4.2 的旧简单实现已被第 0 节的企业级 RAG 方向替代。

---

## 0. 本次会话同步（2026-12-01）

> 本节是 2026-11-29 ~ 12-01 会话的交接摘要。后续接手先读本节，再读后面的一~十节。
> 一句话结论：Phase 0 与 CodeScout 已完成；DocResearcher 改为“企业级 RAG 重建”；Handoff 已提前验证；Phase A schema 已写并**已对 `ai_bot` 执行**。

### 0.1 已完成

| 模块 | 文件 | 状态 |
|---|---|---|
| 状态 / 路由 / 事件 / 配置 | `app/agents/state.py`、`router.py`、`events.py`、`app/config.py` | 完成；路由 25 条单测 |
| CodeScout 只读沙箱 | `app/agents/code_tools.py` | 3 个工具；14 条单测 |
| CodeScout agent | `app/agents/code_scout.py` | prompt + `parse_findings` + 节点；12 条单测 |
| Handoff 能力验证 | `unit_tests/spike_handoff.py` | 5 项全部通过 |
| 父子块设计 | `RAG父子块设计.md`（项目根目录） | 设计定稿，未实现 |
| Phase A schema | `app/models.py`、`alembic.ini`、`alembic/env.py`、`alembic/versions/20261129_0001_phase_a.py` | 模型/迁移已写；已对 `ai_bot` 执行（`0001_phase_a` head） |
| 原始文件存储 | `app/rag/storage.py` | 路径防穿越、原子写；10 条单测 |
| Postgres 任务队列 | `app/rag/jobs.py` | claim/retry/stale 回收；8 条单测 |

Phase 0 路由规则：`plan > both > code > doc > chat`；含糊消息返回 `needs_model=True`，Phase 1 再接模型兜底。
`app/config.py` 新增加：`AGENT_CODE_REPO_ROOT`、`AGENT_SCOUT_MODEL`、`AGENT_VERIFY_ENABLED`、`AGENT_MAX_REVISIONS`。

### 0.2 企业级 RAG 新方向（替代 4.2 的旧简单实现）

- **旧的 `app/agents/doc_researcher.py` 和对应测试已删除**，不要在其上继续。
- 方向：从“一次 dense top-k”改为完整入库链路：
  原始文件落盘 → 异步 worker → 结构感知切块（父块/子块）→ dense + lexical 混合检索 → reranker（后续）→ 引用/拒答 → 评估集。
- **MinerU 4.2.3 本地运行**（Windows conda）：
  - 环境：`E:\MinicondaData\envs\mineru`；模型：`E:\MinicondaData\ai-cache\mineru-home\models`；
  - GPU：ONNX DirectML + llama.cpp，**不需要 PyTorch**；`basic` 档 4 页扫描试卷约 68 秒；
  - 输出 `docvortex.middle v2.0`：`pages[].blocks[]`，block 有 `type/index/bbox/content/level`；bbox 归一化；content span 含 `text/equation_inline`；
  - 批量入库计划用常驻 `mineru-api` 的 V1 Tasks API：`POST /v1/tasks` → `PUT` 上传 → `GET /v1/tasks/{id}` → 下载 `result_url`；端口用 **8001**，避开 FastAPI 8000。
- **原始文件**：本地磁盘卷，按 `document_id/version` 存放；没有原始文件就无法重解析。
- **任务队列**：Postgres `ingestion_jobs` + `FOR UPDATE SKIP LOCKED`，不引入 Redis。
- **Phase A schema**（已写并已对 `ai_bot` 执行）：
  - `documents`：`status/error/original_path/content_hash/version/parse_engine/parse_version/page_count/language/updated_at/ingested_at`；
  - 新表 `ingestion_jobs`；`document_chunks` 本阶段不动；
  - 迁移版本 `0001_phase_a` head；后续迁移仍只跑 `ai_bot`，**不要对 demo 库跑新迁移**。
- **父子块设计**（详见根目录 `RAG父子块设计.md`）：
  - 父块：`parent_level=3`，超长在下一级标题/段落拆，第一版不做小父块合并；
  - 子块：400 token、overlap 50，不跨父块、不跨页，表格不切；
  - 父块 `embedding=NULL`，子块向量化；`parent_chunk_id` 关联；
  - 检索：dense + lexical → RRF → 父块去重/扩展 → token 预算 3500，超预算围绕命中子块 ±300 token 截断。
- **分工**：Claude 负责前置（环境、schema/迁移、接口契约、测试脚手架、评审）；**用户负责 RAG 核心实现**（parser/chunker/indexer/retrieval）。每个 Phase 先给带注释骨架和测试，不整段代写。

### 0.3 Handoff 验证结论

`unit_tests/spike_handoff.py` 已实测：

1. 子图工具返回 `Command(goto="code_scout", graph=Command.PARENT)` 能跳到父图；
2. `handoff_query`、`handoff_count` 能写入父图状态；
3. 父图固定回边 `code_scout -> mentor` 可行；
4. 工具里 `ToolRuntime.state["handoff_count"]` 能读到父图计数，第二次 handoff 被拦下，Scout 只执行一次；
5. HITL 审批 resume 之后，`Command.PARENT` 跳转仍然生效。

**必须处理的坑**：子图通过 `Command.PARENT` 跳出时，跳转前的 `AIMessage(tool_calls)` 不会回写父图，会留下孤儿 `ToolMessage`。实现时要在 `Command.update["messages"]` 中补回触发本次 handoff 的 `AIMessage`。

**结论**：不需要降级为 Supervisor 重路由；Phase 4 Handoff 可延后实现，机制已经验证。

### 0.4 当前待办

1. Phase A：迁移、`storage.py`、`jobs.py` 已完成；下一步 `worker.py` 循环 + 上传改 202/状态查询/删除清原文件；
2. Phase B：MinerU parser 适配 + 父子块 `chunker`（用户实现，Claude 给骨架/测试）；
3. Phase C：已完成（应用层 jieba + `search_text`/tsvector/GIN + embedding 缓存 + reindex；历史 1610 个子块已回填；Milvus 已否决，见 0.7）；
4. Phase D：已完成（dense + lexical + RRF + ACL + 父块扩展 + 软预算）；
5. Phase F：评估集 + reranker 已完成（40 条，hybrid+rerank MRR 0.869）；query 改写、引用/拒答待做；
6. 之后回到多 Agent：Supervisor、Mentor 包装、Critic、Planner、Handoff。

### 0.5 演示环境（暂不展开）

- 已把当前库逻辑复制为 `ai_bot_demo`（同 `ai-bot-postgres` 容器，独立数据库），供演示；
- `docker-compose.demo.yml` 使用现有镜像，只改 `DATABASE_URL` 到 `ai_bot_demo`；
- 今晚的开发只改 `ai_bot`，不要对 `ai_bot_demo` 跑新迁移；
- Docker/WSL 网络问题已临时修复，细节不在本计划展开。

### 0.6 2026-12-03 同步：Phase A/B 完成

> 详细交接见 `docs/HANDOFF-2026-12-03.md`。提交 `909257e`（未 push）。

- **Phase A 收尾**：`worker.py` 消费循环、上传改 202、状态查询、删除清原文件全部完成；
  `storage.original_file_path()` 供 MinerU 使用。
- **Phase B 完成并接线**：
  - `parser/base.py` 数据契约；`parser/local.py` 处理 txt/md；`parser/mineru.py` 调 V1 Tasks API；
  - `chunker.py` 父子块切分完成：父块按标题+token 上限、子块切片/overlap/页边界、表格/代码整块；
  - `pipeline.py` 已从旧 loader/splitter 切到新链路：只给子块 embedding，父块 `embedding=NULL`，父块先 flush 再回填子块 `parent_chunk_id`；
  - 表格从 `structured_content.json` 取 Markdown，meta 带 `table/rows/cols/cross_page`。
- **MinerU 实测**：结果 zip；表格在 middle 是 HTML、structured 是 Markdown；同 sha256 去重时不返回 upload 链接；docx/pptx 原生格式走 flash；pptx 有嵌套 span（已处理）。
- **测试**：单测 98 条、RAG 集成 11 条通过。
- **下一步**：Phase D hybrid retrieval。

### 0.7 2026-12-03 技术选型：评估 Milvus 后决定不采用

> 记录见 `docs/ADR-001-为何不采用Milvus.md`。

- 曾评估 Milvus 2.5（内置 BM25、`hybrid_search`、`chinese/jieba` analyzer），拟替代 PG 的全文 + 向量检索。
- 最终否决：万级 chunk 下 pgvector 足够；PG 在同一引擎、同一事务内完成权限过滤与向量排序，无双写；Milvus 增加 etcd/MinIO 与补偿复杂度。
- Phase C 维持原方案：应用层 jieba → `search_text` → `tsvector` 生成列 → GIN；Phase D 用 SQL 手写 RRF 融合 dense + lexical。
- 原则：技术选型以“合适”为准，不以组件规模为准；面试可讲清取舍。

### 0.8 2026-12-03 同步：Phase C 完成

- 迁移 `0003_phase_c` 已执行：`search_text` + `search_tsv` 生成列 + GIN + `embedding_cache`；
- `indexer.py`：jieba `cut_for_search`、缓存 key 含模型名、批量缓存命中；
- `pipeline.py`：子块落库写 `search_text`，embedding 改走 `embed_children`；
- `reindex.py`：支持 `--all` / `--document-id` / `--mode search-text|embedding|both`；历史 1610 个子块已回填；
- 测试：Phase C 相关 110 条通过；ruff 通过；
- 下一步 Phase D：dense + lexical + RRF + ACL + 父块扩展。

### 0.9 2026-12-03 同步：Phase D 完成

- `retrieval.py` 改为 hybrid：dense 30 + lexical 30 → RRF(k=60) → 父块扩展；
- lexical 用 jieba 分词 + `to_tsquery` OR；ACL 两路过滤，父块查询二次校验；
- 父块不截断，软预算 3500、最多 5 个；返回 `score` 与 `matched_child`；
- 测试：Phase C/D 相关 117 条通过；ruff 通过；
- 下一步 Phase E/F/G：query 改写、reranker、引用/拒答、评估集。

### 0.10 2026-12-03 同步：评估集与 reranker

- 评估集：`eval/rag_eval.json`，40 条问题，覆盖全书 10 章；
- 脚本：`scripts/eval_retrieval.py`，对比 dense / lexical / hybrid / hybrid+rerank；
- 40 条基线：hybrid+rerank MRR 0.869、dense 0.848、hybrid 0.749、lexical 0.546；
- reranker：DashScope `gte-rerank-v2`，失败自动回退 RRF；
- 已知难例：“试错反馈 → 强化学习”留 query 改写；
- 下一步：Phase E/G（query 改写、引用/拒答）或回多 Agent 主线。

---

## 一、背景与目标

### 1.1 现状

项目当前是一个单 Agent 应用：

- 用 `create_agent` 构建，挂了一组 middleware（摘要压缩、人工审批、PII 脱敏、工具限流、重试）。
- 工具有文档 RAG 检索、长期记忆读写、网页搜索、时间、MCP。
- 有完整的 JWT 用户体系、会话 checkpoint、长期记忆 store、SSE 流式输出、暂停/恢复/取消。
- 文档 RAG 已有权限（global/private）和定位信息（PDF 页码、PPT 幻灯片号、Markdown 标题路径）。

### 1.2 改造动机

这个项目的主要目的是**系统学习 Multi-Agent 协同**，不是单纯堆功能。因此架构要满足：

- 每种主流协作模式都有真实落点，而不是为了“多”而多。
- 每个 agent 的职责边界清晰，能单独测试、单独讲解。
- 保留现有工程能力（SSE、暂停取消、记忆、权限），不推倒重来。

业务场景定位为「企业内部培训平台」：

- 管理员上传项目文档，并配置一个服务器本地的代码仓库目录。
- 实习生向系统提问，系统结合文档和代码回答，并给出学习路径。
- Agent 既要知道“文档里怎么写的”，也要知道“代码里怎么实现的”。

### 1.3 已确认的约束

- 代码库通过**服务器本地目录路径**接入，不做 Git 克隆、不做 zip 上传。
- 覆盖四种协作模式：Supervisor 路由 + 并行专家、Planner 规划执行、Critic 反思循环、Handoff 交接。
- **渐进迁移**：现有单 agent 变成 Mentor 子图，聊天接口和前端尽量不动。
- 第一版手写 LangGraph StateGraph，不引入 deepagents 作为主框架（原因见第八节）。

---

## 二、现有系统盘点（哪些能直接复用）

| 能力 | 位置 | 现状 | 在新架构中的用途                         |
|---|---|---|----------------------------------|
| Agent 构建 | `app/agents/bot.py` 的 `get_agent` | create_agent + 全部 middleware + 动态 system prompt | 直接变成 Mentor 子图，不重写               |
| 文档检索 | `app/rag/retrieval.py` 的 `search_knowledge` | 向量检索、scope 权限过滤、页码/幻灯片定位、相似度分数 | DocResearcher 把他彻底重投改造为企业级的RAG设计 |
| 文档工具 | `app/tools/rag_tools.py` | 给模型用的 `search_knowledge_base` | Mentor 保留该工具，另加 DocResearcher 节点 |
| 长期记忆 | `app/memory/long_term.py` | PostgresStore，`users/{id}/profile` 与 `users/{id}/memories` 两个命名空间 | Mentor 继续使用；后续可加 `learning` 命名空间 |
| 会话持久化 | `app/memory/short_term.py` | Postgres checkpointer（同步 + 异步） | 新图直接复用，不改                        |
| 流式与暂停 | `app/routers/chat.py`、`app/services/chat_stream_service.py`、`app/runtime/chat_streams.py` | 生产者/消费者队列、SSE 编码、暂停恢复取消 | 保留队列和 SSE 层，只换“生产者内部的 agent”     |
| 前端 SSE 解析 | `uniapp-frontend/.../utils/stream.ts` | 认 started/delta/done/cancelled/error/approval，未知 type 直接忽略 | 新增事件天然向后兼容，前端可后改                 |
| 测试基础 | `tests/conftest.py` | 真实 DB、清库、注册/上传/对话 fixture | 集成测试继续用                          |

**不要改动的部分**：`app/rag/*`、`app/memory/*`、`app/runtime/chat_streams.py`、`app/models.py`（第一阶段不新增表）。

---

## 三、总体架构

### 3.1 Agent 角色

| Agent | 一句话职责 | 输入 | 输出 | 建议模型 |
|---|---|---|---|---|
| Supervisor | 判断这轮该走哪条路 | 最近一条用户消息、会话摘要 | 路由标签 + 理由 | 小模型 |
| DocResearcher | 只回答“文档里有什么” | 检索查询 | 带标题/页码/片段的证据列表 | 小模型 |
| CodeScout | 只回答“代码在哪、怎么写的” | 代码问题 | 文件路径、行号、代码片段、简要事实 | 小模型 |
| Mentor | 教学：整合证据、讲解、维护学习画像 | 用户消息、证据、历史、长期记忆 | 面向实习生的回答（流式） | 主模型 |
| Critic | 审核回答是否有依据 | Mentor 草稿、证据列表 | 通过/不通过 + 问题清单 | 小模型 |
| Planner | 把学习目标拆成步骤 | 用户目标、目录概览 | 3~5 个学习步骤 | 主模型 |

角色设计原则：

- **DocResearcher 和 CodeScout 只陈述事实，不做教学解释**。解释统一由 Mentor 完成，避免三个 agent 用不同口吻回答。
- **Supervisor 不直接回答用户**，只路由。
- **Critic 不修改内容**，只给意见，修订由 Mentor 做。

### 3.2 一次请求的完整数据流（按顺序描述）

1. 用户通过 `POST /chat/stream` 发消息。现有 API 照常创建 `ChatRun`、注册到 `ChatStreamRegistry`、启动后台生产者协程、返回 SSE 流。
2. 生产者协程不再直接调用单个 agent，而是调用新构建的多 agent 图，开启异步流式执行。
3. 图从 Supervisor 节点开始。Supervisor 获取最近一条用户消息，先跑**纯规则判断**；规则不确定时再调用一次小模型做结构化分类。
4. Supervisor 把路由结果写入共享状态，并向流里发一条“当前 agent = supervisor”的生命周期事件。
5. 根据路由进入分支：
   - `plan`：进入 Planner，生成学习步骤后直接结束，不经过 Mentor。
   - `chat`：直接进入 Mentor（闲聊、概念解释、不需要外部证据的问题）。
   - `doc`：先执行 DocResearcher，产出文档证据，再进入 Mentor。
   - `code`：先执行 CodeScout，产出代码证据，再进入 Mentor。
   - `both`：DocResearcher 和 CodeScout **并行执行**，两者都完成后汇合到 Mentor。
6. 专家节点只把证据写进状态里的 `doc_findings` 或 `code_findings`，**不往对话消息里写内容**。这样并行时不会出现消息顺序问题，也不会把中间过程暴露给用户。
7. Mentor 被调用时，能看到：完整对话历史、用户长期记忆（核心记忆沿用现有 prompt 注入，普通记忆由 Mentor 按需调用 get_user_memories 检索）、以及本轮检索到的证据。Mentor 生成回答，文本逐 token 通过 `stream_mode="messages"` 输出。
8. 流式层只转发 Mentor 产生的文本，其他 agent（Supervisor、Scout、Critic、Planner）的模型输出不进入对话。
9. Mentor 输出完成后，如果开启了审核，进入 Critic。Critic 对照证据检查草稿：有没有编造事实、引用是否指向真实片段。
10. Critic 判断通过，进入 finalize。判断不通过且修订次数未超上限，回到 Mentor 修订；修订时把审核意见作为**临时指令**交给 Mentor，但不写进会话历史。
11. 超过修订上限仍不通过，仍然输出，但在最终回答末尾标注“部分内容未经核实”。
12. finalize 汇总引用信息（文档标题 + 页码、文件路径 + 行号），发一条 citations 事件，然后发 done 事件。
13. 生产者把文本增量、事件依次放进队列；SSE 协程按现有逻辑编码发送，暂停/恢复/取消机制完全不变。

### 3.3 共享状态设计

新图使用一个自定义状态（`AgentState`），字段全部可选，保证旧会话 checkpoint 能恢复：

| 字段 | 含义 | 写入者 | 读取者 | 是否进入 checkpoint |
|---|---|---|---|---|
| `messages` | 对话消息，沿用 add_messages reducer | Mentor、API | 所有节点 | 是 |
| `route` | 本轮路由：doc/code/both/chat/plan | Supervisor | 条件边 | 是 |
| `route_reason` | 路由理由，便于调试 | Supervisor | 无 | 是 |
| `handoff_query` | Handoff 时传给 Scout 的问题 | Mentor | CodeScout | 是 |
| `doc_findings` | 文档证据列表 | DocResearcher | Mentor、Critic | 是（每轮被覆盖） |
| `code_findings` | 代码证据列表 | CodeScout | Mentor、Critic | 是（每轮被覆盖） |
| `plan` | 学习步骤 | Planner | 输出层 | 是 |
| `draft` | Mentor 本轮草稿全文 | Mentor | Critic | 是（可覆盖） |
| `citations` | 归一化引用 | finalize | 输出层 | 是 |
| `critique` | 审核意见 | Critic | Mentor | 是（下一轮开始时清空） |
| `revision_count` | 已修订次数 | Critic 条件边 | 条件边 | 是 |
| `current_agent` | 当前执行的 agent，用于流式事件 | 各节点 | 流式层 | 是 |
| `timeline` | agent 执行轨迹（追加型） | 各节点 | 前端、调试 | 是 |

**关键设计说明**：

- `messages` 只由 Mentor 和 API 写。专家节点不写消息，避免并行分支互相干扰。
- `critique` 和 `draft` 是图内中间产物，不直接展示给用户。
- 旧 checkpoint 里只有 `messages`，新状态字段缺失时按空值处理，不需要数据库迁移。

### 3.4 四种协作模式在图中的落点

| 模式 | 具体体现 | 学习要点 |
|---|---|---|
| Supervisor 路由 | 一个节点产出路由标签，条件边分发到不同专家 | 条件边、状态驱动路由 |
| 并行专家 | `both` 时用 Send 同时触发文档和代码两个节点，汇合到 Mentor | fan-out/fan-in、并行状态合并 |
| 反思循环 | Mentor → Critic → Mentor 的条件回边，设修订上限 | 循环终止条件、防止死循环 |
| 规划执行 | Planner 独立分支，产出结构化步骤 | 结构化输出、独立出口 |
| Handoff | Mentor 通过工具主动把控制权交给 CodeScout，再返回 | 跨子图跳转、Command 机制 |
| Agent-as-tool/子图 | DocResearcher、CodeScout、Mentor 都是独立节点/子图 | 子图组合、输入输出映射 |

---

## 四、各模块详细说明

### 4.1 Supervisor（路由）

**职责**：只看用户意图，决定本轮走哪条路，不生成用户可见内容。

**判断顺序**：

1. 计划类强信号：“帮我上手”“学习路径”“先学什么”“从哪开始”“熟悉项目”“入门路线”。
2. 代码类信号：消息里出现文件路径、`@xxx`、`.py/.java/.ts` 等扩展名、函数名加“在哪定义/实现/调用”等词，或“代码/源码/函数/类/接口/调用链/目录结构”。
3. 文档类信号：“文档/手册/规范/流程/制度/讲义/课件/教材/说明书”加上提问语气。
4. 同时命中代码和文档 → `both`。
5. 都不命中 → `chat`。
6. 规则全都模糊（比如只出现“这个”“怎么弄”），才调用小模型做一次结构化分类。

**输出**：路由标签 + 一句理由。理由写进状态，方便调试和评估。

**验收**：准备 20 条真实问题，人工标注期望路由，规则准确率不低于 85%；剩余交给模型兜底。

### 4.2 DocResearcher（文档检索专家）

> **2026-12-01 更新**：本节旧的“直接调用 `search_knowledge`”的简单实现已删除。DocResearcher 改为**企业级 RAG 链路的消费端**，见第 0 节和项目根目录 `RAG父子块设计.md`。检索不再是单次 dense top-k，而是 dense + lexical + RRF + 父块扩展 + 引用。

**职责**：把用户问题转成检索查询，调用检索接口，返回带定位和父块上下文的证据。不做解释。

**实现要点**：

- Phase D 前先复用 `app/rag/retrieval.py::search_knowledge` 作为兼容包装，保证 `/chat` 不回归；Phase D 后切到 `search_knowledge_v2`（hybrid + ACL + 父块扩展）。
- 可选增强：先用小模型把口语化问题改写成检索友好的查询（multi-query），但第一版先不做。
- 返回结构统一为：文档标题、来源文件名、定位信息（页码/幻灯片号/标题路径）、子块片段、父块内容、相似度/融合分数。
- 检索为空时返回空 findings，交给 Mentor 说明“文档中未找到”，不允许 Mentor 自行编造。

**失败处理**：数据库或 embedding 异常时返回空结果并记录日志，不拖垮整轮对话。

### 4.3 CodeScout（代码侦察专家）

**职责**：在配置的本地仓库里定位代码事实，返回文件路径、行号、片段，不解释业务。

**三个只读工具**：

- 列目录：给定相对路径和深度，返回目录树，忽略依赖和缓存目录。
- 读文件：给定相对路径和行号区间，返回带行号的代码片段，限制单次输出大小。
- 代码搜索：给定正则或关键词和文件 glob，返回匹配的文件、行号、该行内容，限制结果条数。

**沙箱规则（必须全部实现）**：

1. 所有路径先做绝对化解析，解析结果必须位于配置的仓库根目录之内；任何 `..` 越界一律拒绝。
2. 禁止访问敏感文件：`.env`、密钥、证书、`.git` 内部文件、SSH 配置等。
3. 禁止进入依赖和缓存目录：`node_modules`、`.venv`、`__pycache__`、`dist`、`build`。
4. 只读：不提供写文件、删文件、执行命令的能力。
5. 限额：单文件最大 200KB；单次读取最多若干行；单次搜索最多 50 条；单轮最多调用若干次。
6. 工具返回错误时用明确中文说明“路径越界/文件不存在/文件过大”，让模型能自我修正。

**模型策略**：Scout 建议用小模型，因为它的任务是机械的定位和摘录，不需要强推理。可通过 `AGENT_SCOUT_MODEL` 单独配置。

**验收**：

- 问“chat_stream 在哪定义”，应定位到 `app/routers/chat.py` 和 `app/services/chat_stream_service.py`。
- 问“项目目录结构”，应返回顶层目录和主要子包。
- 故意请求 `../../etc/passwd` 或 `.env`，必须被拒绝。

### 4.4 Mentor（教学主 agent）

**职责**：整合证据、组织讲解、维护学习画像、生成最终回答。这是唯一直接对用户说话的 agent。

**实现方式**：把现有 `get_agent` 包装成子图节点。保留全部 middleware：

- 动态 system prompt：注入核心记忆和本轮相关记忆。
- 摘要压缩：长对话自动压缩历史。
- 人工审批：写入记忆前挂起，等待用户确认。
- PII 脱敏、工具限流、重试：全部保留。

**提示词新增内容**：

- 明确告知本轮有哪些文档证据和代码证据，引用时必须标注来源。
- 代码和文档冲突时，以代码为准，并提示“文档可能已过时”。
- 没有证据时不得编造，应说明“文档/代码中未找到”。
- 教学语气：面向实习生，先讲结论再讲细节，适当给出下一步学习建议。

**关键技术风险**：子图能否拿到父图的 store 和 runtime context、HITL 中断能否冒泡到父图、流式消息的节点标识是什么。这三点必须在 Phase 1 先用最小脚本验证，再接入 API。

### 4.5 Critic（审核）

**职责**：检查 Mentor 草稿是否“有依据”，不修改内容。

**检查项**：

1. 草稿里的事实性陈述（版本号、文件路径、页码、流程步骤）能否在证据中找到支撑。
2. 引用是否指向真实存在的文档片段或代码位置。
3. 是否出现了证据里没有的具体数字、名称、API。

**输出**：通过/不通过、未支撑的主张列表、缺失引用列表、给 Mentor 的修订建议。

**循环控制**：

- 最多修订 `AGENT_MAX_REVISIONS` 次（默认 1）。
- 修订时把审核意见作为一条**临时系统指令**注入 Mentor，只在本次调用生效，不写入 checkpoint。
- 超过上限后仍然输出，并在末尾加“部分内容未经核实”提示。

**成本控制**：可以用 `AGENT_VERIFY_ENABLED` 开关；只有 doc/code/both 路由才审核，chat 路由跳过。

### 4.6 Planner（学习规划）

**职责**：把“帮我上手这个项目”“我想学这个框架”拆成可执行的学习步骤。

**输入**：用户目标、用户画像（可选）、项目目录概览（可调用 CodeScout 获取）。

**输出**：3~5 个步骤，每步包含：标题、目标、对应文件或文档、类型（阅读/练习/验证）。

**位置**：Supervisor 判断为 `plan` 时直接进入 Planner，Planner 输出后结束，不进入 Mentor 和 Critic。

**验收**：在配置好仓库的项目上问“帮我上手这个项目”，应给出从入口文件、核心模块到测试的合理顺序，而不是泛泛而谈。

### 4.7 图构建

节点：supervisor、doc_researcher、code_scout、mentor、critic、planner、finalize。

边的规则：

- 起点 → supervisor。
- supervisor 按路由走条件边：plan → planner；chat → mentor；doc → doc_researcher → mentor；code → code_scout → mentor；both → 并行触发两个专家，二者都完成 → mentor。
- mentor → critic（审核开关打开且路由需要审核）或 finalize。
- critic 不通过且未超上限 → mentor；否则 → finalize。
- planner → finalize。
- finalize → 结束。

并行注意：两个专家节点只写 findings，不写 messages，避免状态合并冲突。

Handoff 注意：Mentor 的工具里增加“转交代码侦察”的工具，调用后把控制权转到 CodeScout，Scout 完成后回到 Mentor。必须验证当前版本 `create_agent` 子图是否支持跨父图跳转；不支持就降级成“由 Supervisor 重新路由”，不影响其他功能。

### 4.8 流式与事件协议

**文本转发规则**：只转发 Mentor 节点的模型文本。Supervisor、Scout、Critic、Planner 的模型输出全部丢弃。需要先打印一次流式 metadata，确认多图环境下 Mentor 文本的节点标识，再固定过滤条件。

**新增 SSE 事件**（前端现有解析器会忽略未知 type，向后兼容）：

- agent 生命周期：agent 名称 + 状态（开始/完成）+ 可选的简短摘要。
- citations：引用列表，每项包含来源类型（文档/代码）、标题或路径、定位（页码/行号）、引文片段。
- plan：学习步骤列表。
- 文本增量仍使用现有 delta 字段，可附加 agent 名称，前端暂不依赖。

**不变的部分**：started、awaiting_approval、done、error、cancelled、[DONE]、id 序号、keepalive、暂停恢复逻辑全部保持原样。

---

## 五、分阶段实施

每个阶段结束都必须能启动应用、跑通一轮对话，再进入下一阶段。

### Phase 0：骨架与路由（不改现有行为）

- 在已有的 `app/agents/` 包下新增状态定义、路由规则、事件辅助函数（当前单 agent 在 `bot.py`）。
- `app/config.py` 增加：仓库根目录、Scout 模型名、审核开关、最大修订次数。
- 路由规则写成**纯函数**，不依赖模型、不依赖数据库，方便单测。后续加规则 + LLM 兜底
- 单测放在 `unit_tests/` 而不是 `tests/`，因为 `tests/conftest.py` 会自动初始化真实数据库，纯单测不该依赖它。

**验收**：路由单测覆盖代码/文档/计划/闲聊/混合五类；应用照常启动，聊天行为不变。

### Phase 1：核心图链路

- 新增代码工具与沙箱；新增 CodeScout、DocResearcher、Supervisor、Mentor 包装节点；组装 StateGraph。
- `app/api.py` 的 lifespan 构建新图，替换原来的单个 agent；`app/services/chat_stream_service.py` 的生产者改为调用新图；`app/routers/chat.py` 的 `chat_resume` 同步切换。
- 先做三项技术验证：Mentor 子图能否拿到 store/context；HITL 中断是否照常；流式 metadata 的节点标识。
- 验证通过前不要合并到主链路，可以先写一个独立脚本或临时接口。
- 增强（详见 10.2）：CodeScout 已落地，本阶段补一层**能力边界中介**——工具执行前按 `current_agent` 校验能力清单，所有工具注册收敛到同一份清单，不再散落在提示词里。

**验收**：文档问题、代码问题、综合问题三类都能正确路由并回答；暂停/取消/恢复仍然可用；旧会话能继续聊；一次人为越权调用被能力边界拦截。

### Phase 1.5：可观测性埋点（增强层，详见 10.4）

- 不改变图逻辑，只增加埋点：Supervisor 路由、检索、CodeScout 工具调用、Mentor 模型调用、Critic 判定、回边次数各产出一条 span。
- 在现有 LangSmith tracing 基础上扩展；不照抄补充文档里的工具名，若用 OTel 语义约定只保留稳定属性。
- 全部埋点走开关与采样率，关闭后功能不变。

**验收**：录制一次 `both` 路由的完整执行并回放，能读出“Supervisor 决策 → 两专家并行 → Mentor 汇合”的耗时分布与状态流转。

### Phase 2：Critic

- 新增审核节点和条件回边，加入修订上限。
- 先允许通过配置关闭，便于对比。

**验收**：人为让检索返回空，问一个文档中才有的问题，审核应拦截或标注未核实；正常问题不被误拦。

### Phase 2.5：轨迹评估（增强层，详见 10.3）

- 用测试断言检查“Agent 走的路对不对”：`doc` 不调 CodeScout、`code` 不调文档检索、`both` 两个专家真正并行、`chat` 不触检索、修订只针对被点名问题、Handoff 受上限约束。
- 优先用 `timeline`、节点顺序、工具调用记录做断言，测试中可注入桩模型/桩工具，不依赖真实模型评分。

**验收**：任意一条轨迹偏离预期都会让测试失败；正常路由的轨迹断言全绿。

### Phase 3：Planner

- 新增规划节点和独立出口。
- 可选：规划前调用 CodeScout 看目录结构。
- 增强（详见 10.5）：新增 `users/{id}/learning_progress` 命名空间，Mentor 写、Planner 与 Supervisor 读；Planner 跳过已覆盖步骤，Supervisor 对薄弱概念优先 `both`。写入沿用 HITL 审批。

**验收**：学习类问题返回结构化步骤，且不进入 Mentor/Critic；再次规划能跳过已覆盖内容。

### Phase 4：Handoff

> **2026-12-01 验证结果**：Handoff 机制已在 `unit_tests/spike_handoff.py` 提前验证通过：
> `Command.PARENT` 能跳父图、父图状态能回写、固定回边可行、`handoff_count` 防循环生效、HITL resume 后跳转仍生效。
> 实现注意：子图跳出时，跳转前的 `AIMessage(tool_calls)` 不会回写父图；要在 `Command.update["messages"]` 中补回触发消息，避免孤儿 `ToolMessage`。
> 结论：不需要降级为 Supervisor 重路由；本 Phase 可延后到 RAG 链路稳定后再做。

- Mentor 增加转交工具，封装已验证的 `Command.PARENT` 路径。
- 不支持则降级为由 Supervisor 重路由，并在文档中记录原因。

**验收**：Mentor 遇到纯代码定位问题时能转交 Scout，Scout 返回后 Mentor 继续组织回答；父图消息序列完整，没有孤儿工具消息。

### Phase 4.5：元控制最小实验（可选，降级项，详见 10.6）

- **不进入主链路**，默认开关关闭。只在 Planner 执行中允许一次“临时模式覆盖”（如从 `plan` 临时切到 `code` 补证据，完成后回到 `plan`），并记录覆盖前后的状态。
- 若实验发现状态难以收敛，就只保留设计记录作为学习产出，不实现。

**验收**：临时覆盖后回到 `plan` 上下文连续、不丢步骤；覆盖次数受硬上限约束。

### Phase 5：前端与测试

- 前端解析 agent/citations/plan 事件，按角色区分气泡。
- 补齐单测、集成测试、路由评估集。
- 增强（详见 10.7）：加轻量逐轮在线评估——统计路由兜底率、Critic 拒绝率、HITL 触发率、工具错误率、修订次数分布，只观测不阻塞，新增事件向后兼容。
- 更新 README/架构文档。

**验收**：前端能看到“文档检索中/代码侦察中”的状态和引用来源；测试全绿。

---

## 六、测试与验证

### 6.1 单元测试（不连数据库、不调模型）

- 路由规则：五类输入 + 边界情况（空消息、纯标点、中英混合）。
- 代码工具沙箱：路径穿越、敏感文件、超大文件、结果条数上限。
- 状态 reducer：并行 findings 合并、messages 追加、修订计数。
- Critic 输出解析：通过/不通过/超限三种路径。
- 能力边界：每个 Agent 只能调用清单内工具；越权调用被拒绝并记为安全事件（10.2）。
- 轨迹断言：路由 → 节点序列符合预期，用桩模型/桩工具执行，不调真实模型（10.3）。

### 6.2 集成测试（真实 DB，少量真实模型调用）

沿用现有 `tests/conftest.py` 的注册/上传/对话 fixture：

- 文档问题：上传带唯一标记的文档，提问，回答引用该标记。
- 代码问题：配置仓库指向本项目，问函数位置，回答包含文件路径。
- 综合问题：同时出现文档和代码证据。
- 计划问题：返回步骤列表。
- HITL：触发记忆写入审批，`/chat/resume` 正常。
- 旧会话兼容：改造前创建，改造后继续。
- 暂停/恢复/取消：沿用手动验证或现有测试。
- 轨迹：`doc` 路由不出现 CodeScout 工具调用；`both` 两个专家的执行时间窗重叠（真并行）；`chat` 不触发检索工具。
- 能力边界越权：构造一次越权调用，确认被拦截且记录安全事件。

### 6.3 需要记录的指标（用于学习对比，不追求生产级）

- 路由准确率（人工标注 20 条）。
- 代码定位准确率（问题 → 期望文件/行号）。
- 引用准确率（引用是否真的支撑结论）。
- 单轮平均 token 与耗时（对比单 agent 基线）。

### 6.4 三层评估体系（增强层，详见 10.3 与 10.7）

| 层 | 回答的问题 | 实现 | 位置 |
|---|---|---|---|
| 第一层：最终答案 | 答案对不对、引用是否支撑结论 | 6.3 的指标，作为回归基线 | 已有 |
| 第二层：轨迹 | Agent 走的路对不对（是否走了多余步骤、并行是否真并行） | 测试断言，不依赖模型评分 | Phase 2.5 |
| 第三层：逐轮在线 | 生产流量里是否有异常（兜底率、拒绝率飙升） | 轻量规则/小模型统计，只观测不阻塞 | Phase 5 |

原则：最终答案评估必要但不充分；一个结论正确但走了 20 步、调了 3 次无关工具的请求，轨迹分数应不及格。

---

## 七、风险与降级方案

| 风险 | 先验证什么 | 降级方案 |
|---|---|---|
| Mentor 子图拿不到父图 store/context | Phase 1 最小脚本 | Mentor 改普通节点，手动注入记忆 |
| 子图 HITL 中断不冒泡 | 触发一次记忆审批 | HITL 移到父图 middleware |
| 流式节点标识不确定 | 打印 metadata | 用 checkpoint namespace 前缀过滤 |
| Handoff 跨图跳转不支持 | Phase 4 单独验证 | Supervisor 重路由替代 |
| 旧 checkpoint 与新状态不兼容 | 改造前后同一会话 | 字段全部可选，必要时做迁移脚本 |
| 并行分支状态冲突 | 并行跑一次 both | 退回串行执行 |
| 路由误判 | 20 条评估集 | 默认 both 或 chat 兜底 |
| 多 agent 成本翻倍 | 记录 token | Scout/Critic 用小模型，chat 路由跳过 Critic |
| 能力清单与实际工具漂移（授权了但已删、注册了但未授权） | 清单与工具注册同源 + 启动自检 | 启动时校验每个注册工具都被授权、每个授权项都存在 |
| 增强层拖慢主链路交付 | 每条增强是否独立可开关 | 主链路优先，增强项可延后或只写文档（如元控制） |
| 可观测性引入额外依赖与开销 | 采样率、开关、对延迟的影响 | 关闭埋点后功能不变；依赖阻塞时退化为关键节点时间戳日志 |

---

## 八、可选增强：Deep Agents 能带来什么

### 8.1 它是什么

`deepagents` 是 LangChain 官方提供的“深度 agent”实现（PyPI 当前最新版本约 0.7.43，迭代很快），本质是一个构建在 LangGraph 之上的高层封装，把 Claude Code / Manus 这一类 agent harness 的常见能力产品化：

- 规划：内置待办列表工具，模型可以自己创建、更新任务清单。
- 文件系统：内置列目录、读文件、写文件、编辑文件、搜索等工具，支持可插拔后端。
- 子 agent：主 agent 通过一个“task”工具把子任务委派给配置好的子 agent，子 agent 有独立提示词和工具集，返回结论。
- 上下文管理：工具结果可以卸载到文件，长任务时自动压缩上下文。
- 与 LangGraph 兼容：最终产物仍是一个 StateGraph，可以接 checkpointer、store、middleware、流式。

### 8.2 它相对当前方案能新增的能力

1. **零代码规划**：不用自己写 Planner 节点和提示词，内置待办工具就能生成、更新、勾选任务。Planner 从“一个自定义节点”变成“给主 agent 开一个内置工具”。
2. **配置式子 agent**：现在的 Supervisor + 专家是你手写节点和边；deepagents 里可以声明子 agent 列表，主 agent 按需委派，不用手动维护每条边。
3. **文件化中间产物**：检索到的文档片段、Scout 读到的代码，可以写到工作区文件，主 agent 按需读取，而不是把所有内容塞进上下文。这能显著缓解上下文膨胀，也是“深任务”场景的关键。
4. **上下文卸载与自动压缩**：长任务里把历史工具结果落盘，只保留摘要和文件引用。
5. **更接近真实 agent 产品的交互形态**：任务清单、工作区、子任务委派，用户体验上更像一个“数字员工”，而不是一个聊天框。

### 8.3 与本方案的映射关系

| 本方案手写部分 | deepagents 对应能力 | 能否直接替代 |
|---|---|---|
| Planner 节点 | 内置待办列表工具 | 能，但输出格式要适配前端 |
| Supervisor + 条件边 | 主 agent + 子 agent 委派 | 部分能，路由可控性会下降 |
| CodeScout 的 fs 工具 | 内置文件系统工具 | 工具能替代，但沙箱约束要自己加 |
| DocResearcher | 仍需自定义检索工具 | 不能，业务检索要自己写 |
| Critic 循环 | 无内置审核 | 不能，仍需自己实现（可做成 middleware） |
| 并行 fan-out | 子 agent 委派偏串行 | 需要自己控制 |

结论：deepagents 能省掉**规划和子 agent 调度**这两块样板代码，但业务检索、审核、权限沙箱仍然要自己写。

### 8.4 不建议现在直接切换的原因

- 学习目标：你现在要学的是**多 agent 怎么协作**——节点、边、状态、条件跳转、并行汇合。这些恰恰是 deepagents 封装掉的部分。先手写一遍，再对照 deepagents，才能理解“它替你做了什么”。
- 版本风险：0.7.x 迭代快，API 和参数名可能变；项目现有 middleware、HITL、SSE 协议需要逐项验证兼容性。
- 文件系统差异：deepagents 默认的文件系统是**虚拟的**（存在图状态里），要读真实代码仓库需要配置指向真实目录的后端，并自己加只读、路径白名单、敏感文件过滤。否则等于把整个仓库暴露给模型。
- 可观测性：现有 SSE 协议、暂停取消、审批流程都是围绕单 agent 写的，换成 deepagents 后事件模型要重做。

### 8.5 建议的使用方式（第二阶段对照实验）

1. 先把第八节之前的方案完整实现一版，保留所有手写节点和边，作为基线。
2. 另起一个分支或独立模块，用 deepagents 重写“Supervisor + Planner + 子 agent 委派”这一层，业务工具（文档检索、代码沙箱、Critic）复用。
3. 用同一组 20 条问题对比：代码量、路由可控性、token 消耗、响应延迟、调试难度。
4. 把对比结论写进项目文档——这本身就是很好的学习产出，也能说明你为什么选择手写还是 deepagents。

### 8.6 如果决定采用 deepagents，改造要点

- 新增依赖并锁定版本，不要直接追最新。
- 为真实代码仓库配置文件系统后端，并实现只读、路径白名单、敏感文件过滤；不能直接开放整个磁盘。
- 子 agent 的提示词和工具集要显式声明，避免主 agent 把代码检索和文档检索混在一起。
- 审核（Critic）仍要自己实现，建议做成主 agent 的 middleware 或在子图外包裹。
- SSE 事件需要适配 deepagents 的流式输出，把子 agent 的工具调用、待办更新转换成前端认识的事件类型。
- 现有 HITL 审批要验证能否继续工作；如果不行，把审批移到图外层。

### 8.7 附：同期的 RAG 框架化选项（调包路线备忘）

背景：当前 RAG（parser / 父子块 chunker / 混合检索）是手写实现，目的是在项目中吃透原理；长期方向是优先使用成熟框架，手写只是学习阶段的选择。如果第二阶段引入 deepagents 做 agent 编排层，检索层可以同期评估框架化——两者互不冲突，框架只藏在 DocResearcher 这个工具后面，对外接口不变。

市场分层（只列与本项目相关的）：

| 层 | 代表 | 与本项目的关系 |
|---|---|---|
| RAG 优先框架 | **LlamaIndex** | 最对口：`Node` / `NodeParser` / `IngestionPipeline` / `Retriever` 覆盖当前手写链路 |
| 通用编排 | LangChain（已用）、Haystack | LangChain 的 RAG 组件分散、靠手工组合；Haystack 无必要引入 |
| 平台型 | Dify、RAGFlow、FastGPT | 低代码/自托管知识库平台，和代码库形态不一致，仅作参考 |
| 专项 | MinerU / Unstructured / Docling（解析）、GraphRAG（全局问题） | 解析已用 MinerU；GraphRAG 成本高，暂不考虑 |

父子块的现成实现对照：

| 实现 | 机制 | 备注 |
|---|---|---|
| LangChain `ParentDocumentRetriever` / `MultiVectorRetriever` | 子块存向量库，按 id 取父块 | 与现设计最接近；但无混合检索、无 token 预算截断，ACL 下推不便 |
| LlamaIndex `SentenceWindowNodeParser` + `MetadataReplacementPostProcessor` | 句子节点 + 前后窗口，命中后换回窗口原文 | 固定句窗，不按标题层级 |
| LlamaIndex `HierarchicalNodeParser` + `AutoMergingRetriever` | 多层级切块，命中集中在同一父节点时自动合并 | 比“固定返回父块”更聪明，但参数更黑盒 |

迁移时仍需自己补的部分（现成包不直接覆盖）：

- dense + lexical 混合检索与 RRF 融合；
- `scope/owner_id` 权限过滤下推到 SQL（PG 向量库集成做自定义过滤要写胶水）；
- 父块 token 预算截断（围绕命中子块 ±300 token）；
- SSE 事件、引用、拒答协议保持不变，检索层只换实现。

建议：不现在迁移。等第二阶段做 deepagents 对照实验时，用 D 阶段之后建好的评估集，比较“手写 vs LlamaIndex 封装”的召回质量与代码量，把结论补回本节。

### 8.8 一句话总结

deepagents 能让这个项目更快长出“规划、子任务委派、文件工作区”这些能力，但它**替代不了你要学的多 agent 协作原理**。建议把它当作第二版对照实验，而不是第一版地基。

---

## 九、执行顺序与交接说明

给后续接手的开发者的阅读顺序：

0. 先读第 0 节（2026-12-01 同步），确认已完成项、企业级 RAG 新方向和待办。
1. 先读本文第三节（架构与数据流）和第四节（模块职责），理解每个 agent 为什么存在。
2. 再读第二节的复用清单，确认哪些现有代码不要重写。
3. 按第五节从 Phase 0 开始，每个阶段结束跑第六节对应的验证。
4. 遇到第七节列出的风险点，先做小验证，不要直接改主链路。
5. 增强层（能力边界、轨迹评估、可观测性、学习进度记忆、在线评估、元控制实验）先读第十节的总取舍表，按优先级插入，不要五条同时上。

需要特别保护的不变量：

- 现有 SSE 协议字段和暂停/恢复/取消行为不能退化。
- 文档检索的 global/private 权限过滤不能绕过。
- 代码工具必须只读且限制在仓库根目录内。
- 旧会话必须能继续对话。
- Mentor 的 HITL 审批必须仍然生效。

每阶段完成后至少确认：

- 应用能启动，`/chat/stream` 能正常返回。
- 一轮普通对话、一轮带工具调用、一轮暂停/恢复都正常。
- 新增单测通过，已有测试没有回归。

---

## 十、增强层：基于《架构演进升级计划》的取舍与落位

> 《架构演进升级计划.md》是本文的补充文档，提出五条“结构性加深”。本节把它们逐条消化为可执行项：**哪些采纳、落在哪个 Phase、验收与降级**。原则与主计划一致：不推翻 Phase 1~5，只做插入式增强；每条增强都有独立开关，关闭后行为与主计划一致。

### 10.1 总取舍表

| 增强项 | 判断 | 落位 | 优先级 |
|---|---|---|---|
| 能力边界中介 | 采纳。CodeScout 已落地，本应同步做，补起来成本最低 | Phase 1 后补 | 最高 |
| 轨迹评估 | 采纳。最能证明「多 Agent 走对了路」，可写成测试断言 | Phase 2 之后 | 高 |
| OTel 可观测性 | 采纳方向，但实现方案要换，不照抄补充文档的工具名 | Phase 1.5 | 中 |
| learning_progress 记忆命名空间 | 采纳，依赖 Planner | Phase 3 内 | 中 |
| 逐轮在线评估 | 采纳轻量版：只统计、不阻塞 | Phase 5 内 | 低 |
| 元控制 / 模式动态切换 | 降级：只做最小实验与文档，不进主链路 | Phase 4 之后，可选 | 最低 |

判断依据：能力边界与轨迹评估杠杆最高（实现小、能讲清、能落成测试）；可观测性值钱但有依赖成本；元控制对第一版是过度设计，会抬高状态复杂度，与「渐进、可验证」的原则冲突。

### 10.2 能力边界中介（采纳，Phase 1 后补）

**目标**：把安全从「信任每个 Agent 自觉不越权」变成「结构上不可越权」。

**设计**：

- 为每个 Agent 声明一份**显式能力清单**，作为图构建时的配置，而不是写在提示词里。建议：Supervisor 无工具；DocResearcher 只有文档检索；CodeScout 只有 `fs:read:repo`；Mentor 有文档检索、记忆读写、`handoff:code_scout`；Planner 只读学习进度与目录。
- 在工具执行前加一个**中介层**：检查当前节点（`current_agent`）调用的工具是否在其清单内；越权直接拒绝，返回中文错误，并把事件写入 `timeline` 与日志（记为安全事件）。
- 清单与工具注册**同源**：新增工具时若未挂到任何 Agent 清单，启动自检要报警，避免「注册了却没授权」或「授权了但已删除」的漂移。

**为什么不是提示词约束**：提示词只是建议，模型可能被诱导绕过；能力清单是执行前的硬检查，与模型输出无关。

**验收**：

- 单测覆盖：每个 Agent 只能调用清单内工具；越权调用返回拒绝且被记录。
- 人为构造一次越权（如让 Supervisor 调检索），确认被拦截而不是执行。
- 关闭中间层时行为退回当前版本，用于对比。

**降级**：若中介影响流式或 HITL（理论上不应），先降级为「只告警不拦截」，清单保留为文档，后续再强制。

### 10.3 轨迹评估（采纳，Phase 2 之后）

**要回答的问题**：Agent 走的路对不对——结论正确但走了 20 步、调了 3 次无关工具，轨迹应当不及格。

**断言清单**（写成单测/集成测试，不依赖模型评分）：

- `doc` 路由的执行序列不出现 CodeScout 的工具调用。
- `code` 路由不出现文档检索工具调用。
- `both` 路由两个专家**真正并行**：用时间窗重叠或并发标记验证，而不是先后串行。
- `chat` 路由不触发任何检索工具。
- Critic 不通过后的修订只针对被点名问题：回边次数不超过 `AGENT_MAX_REVISIONS`，超限后最终回答尾部有「部分内容未经核实」标记。
- Handoff 次数受 `handoff_count` 上限约束，不出现无限转交。

**实现方式**：优先用图的 `timeline`、节点执行顺序、工具调用记录做断言；测试中可注入桩模型/桩工具，避免真实模型的不确定性；需要真实模型的分支单独标记为集成测试。

### 10.4 可观测性埋点（采纳，Phase 1.5）

**目标**：回答「Agent 为什么失败、失败发生在哪一层」，而不只是把 `timeline` 给前端看。

**落位**：不改变图逻辑，只增加埋点，作为 Phase 1 与 Phase 2 之间的独立阶段。

**要覆盖的 span**：Supervisor 路由（含 `route_reason` 与是否走模型兜底）、DocResearcher 检索（查询、命中数、相似度分布）、CodeScout 每次工具调用（工具名、参数概要、是否被沙箱拒绝）、Mentor 模型调用（token 与耗时）、Critic 判定（通过/不通过、未支撑主张数）、回边次数。

**工具选型警告**：补充文档提到的 `agentwatch` / 一行 `trace_graph` 无法确认真实可用，**不要照抄**。现有工程已接入 LangSmith tracing（见 `unit_tests/test_langsmith_tracing.py`），优先在它基础上扩展；若确需 OTel GenAI 语义约定，用成熟的 LangChain instrumentation 包，只保留稳定属性，不追逐未定稿约定。

**验证**：录制一次 `both` 路由的完整执行并回放，确认「Supervisor 决策 → 两个专家并行 → Mentor 汇合」的耗时分布与状态流转符合预期；`route_reason`、`critique`、`revision_count` 在 trace 中可读。

**降级**：埋点全部走开关与采样率；关闭后功能不变，只少 span。依赖引入阻塞时，先只保留关键节点的时间戳与状态日志作为最小可观测性。

### 10.5 学习进度记忆命名空间（采纳，Phase 3）

**命名空间**：在现有 `users/{id}/profile`、`users/{id}/memories` 之外新增 `users/{id}/learning_progress`。

**写入者与读者**：只由 Mentor 写；Planner 与 Supervisor 读。Scout、Critic、DocResearcher 不碰。

**内容结构**（结构化学习状态，不是对话摘要）：已覆盖的文档模块、已讲解的代码文件/函数、实习生反复追问的概念（薄弱点标记）、最近一次学习路径的进度。

**写入时机**：一次 Planner 规划成功、或一次成功教学回答之后。写长期记忆属于敏感动作，沿用现有 HITL 审批；审批被拒则不写进度。

**消费方式**：Planner 生成步骤时跳过已覆盖内容；Supervisor 若检测到用户追问已标记为薄弱的概念，可优先路由到 `both`。

**深度**：记忆从「Mentor 的历史检索附件」变成「参与多 Agent 决策的结构化信号」。

**验收**：完成一次规划后再次请求，Planner 能跳过已覆盖步骤；对薄弱概念的追问命中 `both` 路由。**降级**：进度写空或读失败时，Planner 与 Supervisor 按无进度处理，不影响主流程。

### 10.6 元控制最小实验（降级，Phase 4 之后，可选）

**为什么降级**：在既有图里实现「模式内临时切换并回到原上下文」，会显著抬高状态复杂度，且第一版收益主要是演示、不是能力。主计划保持 Supervisor 静态路由 + Handoff。

**实验边界**：只在 Planner 执行过程中允许**一次**临时模式覆盖（如从 `plan` 临时切到 `code` 补证据，完成后回到 `plan`）；记录覆盖前后的状态；默认开关关闭，不进主链路。

**验收**：重新进入 `plan` 时上下文连续、不丢步骤；覆盖次数受硬上限约束。若实验表明状态难以收敛，就只保留本文设计记录作为学习产出，不实现。

### 10.7 逐轮在线评估（采纳轻量版，Phase 5）

**信号清单**（只统计、不阻塞、不影响回答）：路由兜底率（规则模糊转模型的比例）、Critic 拒绝率、HITL 触发率、工具错误率（沙箱拒绝/文件不存在/超时）、修订次数分布、平均 token 与耗时。

**实现**：优先用规则统计，必要时加轻量分类器；指标可只写日志或内部接口，不要求前端展示。**注意**：新增指标事件必须向后兼容，不改变现有 SSE 字段含义。

**验收**：跑一组问题后能读出上述分布；异常升高（如 Critic 拒绝率飙升）能作为回归信号。

### 10.8 与主计划必须同时满足的不变量

- 所有增强项都有开关，关闭后行为与主计划一致。
- 能力边界不得绕过文档检索的 global/private 权限，也不得放宽代码沙箱。
- 可观测性与评估埋点不得改变图的逻辑、不得阻断流式输出。
- 新增指标/事件遵循「前端忽略未知 type」的兼容约定。