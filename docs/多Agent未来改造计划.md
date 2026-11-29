# 多 Agent 协同改造计划（详细执行说明）

> 本文是给后续接手的开发者或 AI agent 看的执行说明书，描述「做什么、为什么、验收标准」，不提供可直接粘贴的代码。真正实现时按阶段推进，每阶段独立可运行、可验证。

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

| 能力 | 位置 | 现状 | 在新架构中的用途 |
|---|---|---|---|
| Agent 构建 | `app/agents/bot.py` 的 `get_agent` | create_agent + 全部 middleware + 动态 system prompt | 直接变成 Mentor 子图，不重写 |
| 文档检索 | `app/rag/retrieval.py` 的 `search_knowledge` | 向量检索、scope 权限过滤、页码/幻灯片定位、相似度分数 | DocResearcher 直接调用 |
| 文档工具 | `app/tools/rag_tools.py` | 给模型用的 `search_knowledge_base` | Mentor 保留该工具，另加 DocResearcher 节点 |
| 长期记忆 | `app/memory/long_term.py` | PostgresStore，`users/{id}/profile` 与 `users/{id}/memories` 两个命名空间 | Mentor 继续使用；后续可加 `learning` 命名空间 |
| 会话持久化 | `app/memory/short_term.py` | Postgres checkpointer（同步 + 异步） | 新图直接复用，不改 |
| 流式与暂停 | `app/routers/chat.py`、`app/services/chat_stream_service.py`、`app/runtime/chat_streams.py` | 生产者/消费者队列、SSE 编码、暂停恢复取消 | 保留队列和 SSE 层，只换“生产者内部的 agent” |
| 前端 SSE 解析 | `uniapp-frontend/.../utils/stream.ts` | 认 started/delta/done/cancelled/error/approval，未知 type 直接忽略 | 新增事件天然向后兼容，前端可后改 |
| 测试基础 | `tests/conftest.py` | 真实 DB、清库、注册/上传/对话 fixture | 集成测试继续用 |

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

**职责**：把用户问题转成检索查询，调用现有 `search_knowledge`，返回证据。不做解释。

**实现要点**：

- 复用 `app/rag/retrieval.py::search_knowledge`，它已经处理 global/private 权限、相似度阈值、页码定位。
- 可选增强：先用小模型把口语化问题改写成检索友好的查询（multi-query），但第一版先不做。
- 返回结构统一为：文档标题、来源文件名、定位信息（页码/幻灯片号/标题路径）、片段内容、相似度。
- 检索为空时明确返回“没有找到相关文档”，交给 Mentor 决定是追问还是说明没查到，不允许 Mentor 自行编造。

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
- 路由规则写成**纯函数**，不依赖模型、不依赖数据库，方便单测。
- 单测放在 `unit_tests/` 而不是 `tests/`，因为 `tests/conftest.py` 会自动初始化真实数据库，纯单测不该依赖它。

**验收**：路由单测覆盖代码/文档/计划/闲聊/混合五类；应用照常启动，聊天行为不变。

### Phase 1：核心图链路

- 新增代码工具与沙箱；新增 CodeScout、DocResearcher、Supervisor、Mentor 包装节点；组装 StateGraph。
- `app/api.py` 的 lifespan 构建新图，替换原来的单个 agent；`app/services/chat_stream_service.py` 的生产者改为调用新图；`app/routers/chat.py` 的 `chat_resume` 同步切换。
- 先做三项技术验证：Mentor 子图能否拿到 store/context；HITL 中断是否照常；流式 metadata 的节点标识。
- 验证通过前不要合并到主链路，可以先写一个独立脚本或临时接口。

**验收**：文档问题、代码问题、综合问题三类都能正确路由并回答；暂停/取消/恢复仍然可用；旧会话能继续聊。

### Phase 2：Critic

- 新增审核节点和条件回边，加入修订上限。
- 先允许通过配置关闭，便于对比。

**验收**：人为让检索返回空，问一个文档中才有的问题，审核应拦截或标注未核实；正常问题不被误拦。

### Phase 3：Planner

- 新增规划节点和独立出口。
- 可选：规划前调用 CodeScout 看目录结构。

**验收**：学习类问题返回结构化步骤，且不进入 Mentor/Critic。

### Phase 4：Handoff

- Mentor 增加转交工具，验证跨图跳转能力。
- 不支持则降级为由 Supervisor 重路由，并在文档中记录原因。

**验收**：Mentor 遇到纯代码定位问题时能转交 Scout，Scout 返回后 Mentor 继续组织回答。

### Phase 5：前端与测试

- 前端解析 agent/citations/plan 事件，按角色区分气泡。
- 补齐单测、集成测试、路由评估集。
- 更新 README/架构文档。

**验收**：前端能看到“文档检索中/代码侦察中”的状态和引用来源；测试全绿。

---

## 六、测试与验证

### 6.1 单元测试（不连数据库、不调模型）

- 路由规则：五类输入 + 边界情况（空消息、纯标点、中英混合）。
- 代码工具沙箱：路径穿越、敏感文件、超大文件、结果条数上限。
- 状态 reducer：并行 findings 合并、messages 追加、修订计数。
- Critic 输出解析：通过/不通过/超限三种路径。

### 6.2 集成测试（真实 DB，少量真实模型调用）

沿用现有 `tests/conftest.py` 的注册/上传/对话 fixture：

- 文档问题：上传带唯一标记的文档，提问，回答引用该标记。
- 代码问题：配置仓库指向本项目，问函数位置，回答包含文件路径。
- 综合问题：同时出现文档和代码证据。
- 计划问题：返回步骤列表。
- HITL：触发记忆写入审批，`/chat/resume` 正常。
- 旧会话兼容：改造前创建，改造后继续。
- 暂停/恢复/取消：沿用手动验证或现有测试。

### 6.3 需要记录的指标（用于学习对比，不追求生产级）

- 路由准确率（人工标注 20 条）。
- 代码定位准确率（问题 → 期望文件/行号）。
- 引用准确率（引用是否真的支撑结论）。
- 单轮平均 token 与耗时（对比单 agent 基线）。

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

### 8.7 一句话总结

deepagents 能让这个项目更快长出“规划、子任务委派、文件工作区”这些能力，但它**替代不了你要学的多 agent 协作原理**。建议把它当作第二版对照实验，而不是第一版地基。

---

## 九、执行顺序与交接说明

给后续接手的开发者的阅读顺序：

1. 先读本文第三节（架构与数据流）和第四节（模块职责），理解每个 agent 为什么存在。
2. 再读第二节的复用清单，确认哪些现有代码不要重写。
3. 按第五节从 Phase 0 开始，每个阶段结束跑第六节对应的验证。
4. 遇到第七节列出的风险点，先做小验证，不要直接改主链路。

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