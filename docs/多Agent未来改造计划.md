# 发布风险审查改造计划（详细执行说明）

> **2026-12-04 起，本文件是当前执行计划。**
> 旧的“聊天式实习生学习助手 + Supervisor/Mentor”多 Agent 方案已暂停，完整内容归档在
> `docs/archive/多Agent聊天方案-已暂停-2026-12-04.md`，保留作为备选设计与学习记录。
>
> 决策记录：`docs/ADR-002-场景转向-发布风险审查.md`
> 本轮交接：`docs/HANDOFF-2026-12-04.md`
> RAG 状态、环境与测试命令：`docs/HANDOFF-2026-12-03.md` §1~§8
> 切块细节：根目录 `RAG父子块设计.md`

---

## 0. 当前状态与结论

> **2026-12-07 架构补充**：双入口与双知识库的决策见
> `docs/ADR-003-双入口与双知识库.md`，接口与实现契约见 `docs/多Agent架构-v2.md`。
> 本文仍是审查 workflow 的执行计划。

- RAG Phase A/B/C/D + 评估/reranker 已完成：父子块、jieba + tsvector、pgvector、RRF、DashScope rerank、40 条评估集（hybrid+rerank MRR 0.869）。
- 现有聊天单 Agent 可运行，SSE、暂停/恢复、HITL、记忆、CodeScout 沙箱都已具备。
- **多 Agent 主攻方向改为“发布风险审查报告生成器”**：输入仓库 + base/head commit + 文档库，输出带证据的 Markdown 风险报告。

**为什么转**：

- 原“实习生问答”是 Q&A 场景，单 Agent + 工具即可覆盖，多 Agent 主要增加延迟、token 和调试成本；
- 多 Agent 要有落点，必须是“多部分制品 + 异质证据 + 并行 + 独立校验”的任务；
- 发布风险审查同时用上现有 RAG、CodeScout 和代码仓库，评估客观、出错代价低、演示具体。

**一句话**：RAG 和 CodeScout 不浪费；换的是任务形态，不是技术栈。

---

## 1. 目标与约束

### 1.1 产品目标

给一个代码变更（PR / commit range），自动生成一份可审阅的风险报告：

- 改了什么（文件、符号、配置、迁移、依赖、测试）；
- 文档怎么规定的，代码实际是什么，是否冲突；
- 可能影响什么，建议补什么测试；
- 怎么灰度、怎么回滚；
- 每条结论都能溯源。

**定位是建议清单，不是发布闸门。** 错了不会造成事故，人工确认后再使用。

### 1.2 已确认约束

- **任务式报告，不是聊天入口**：v1 用 CLI 或 `POST /release-review`，跑完出报告；聊天只作为报告后的追问（后续）。
- **确定性图**：阶段、检查项、预算、输出结构写死；LLM 只在节点内部做提取/摘要/写作，不做自由路由。
- **复用现有 RAG 与 CodeScout**：不重写检索、不重写沙箱。
- **独立模块 `app/review/`**：v1 不改现有聊天主链路。
- **v1 不新增数据库表**：报告与中间产物写本地文件（如 `data/reviews/{job_id}/`）。
- **代码库只读**：复用 CodeScout 沙箱规则；不写文件、不执行命令。
- 用户负责核心实现；Claude 给契约、骨架、测试清单与评审。

### 1.3 非目标（v1 不做）

- 历史事故检索（v1.5）；
- 自动改代码、自动发 PR、自动合并；
- 聊天式多轮研究；
- 三语言实现（Python/Java/Go 移植）；
- 前端大改；
- 新增数据库迁移。

> 注（2026-12-07）：`review_jobs`（D2）与 `chat_kb`（D3）属于
> `docs/ADR-003-双入口与双知识库.md` 的双入口/双知识库路线，不在本文件的审查 v1
> 范围内；需要新增表时另开迁移，不受“v1 不新增数据库迁移”约束。

---

## 2. 现有资产与复用

| 能力 | 位置 | 在新方案中的用途 | 是否修改 |
|---|---|---|---|
| 文档 RAG | `app/rag/*`、`search_knowledge` | 检索规范/架构/部署文档，产出证据卡 | 不改代码，新增文档集合 |
| 代码沙箱 | `app/agents/code_tools.py` | 读文件、搜索、列目录 | 复用；新增只读 `git diff` 工具 |
| CodeScout 解析 | `app/agents/code_scout.py` | 结构化 findings 的思路 | 复用思路，不直接复用节点 |
| 路由纯函数 | `app/agents/router.py` | 可参考，不进入 v1 | 不改 |
| 聊天 Agent | `app/agents/bot.py`、`app/services/chat_stream_service.py` | v1 不使用 | 不改 |
| 会话/记忆 | `app/memory/*` | v1 不使用 | 不改 |
| HITL | `chat_stream_service` / middleware | v2 报告审批 | v1 不接 |
| 测试基础 | `tests/conftest.py` | 集成测试 | 复用 |
| 配置 | `app/config.py` | 仓库根目录、模型配置 | 只加必要项 |

**不要改动**：`app/rag/*`、`app/agents/bot.py`、`app/services/chat_stream_service.py`、`app/models.py`（v1 不新增表）。

---

## 3. 产品形态与范围

### 3.1 输入

- 仓库路径（必须是配置的仓库根目录之内）；
- `base` 与 `head`（commit、分支或 PR 号）；
- 文档库（规范、架构、部署手册、API 文档）；
- 可选：测试覆盖率报告、CI 结果（v2）。

### 3.2 输出：Markdown 报告

固定章节：

1. **变更摘要**：文件、符号、配置键、DB 迁移、依赖、测试；
2. **文档一致性**：配置/API/迁移与文档描述的冲突；
3. **风险项**：严重度、证据、建议测试、灰度/回滚提示；
4. **历史相似变更**（v1.5）；
5. **测试与可观测性缺口**；
6. **发版检查清单**；
7. **引用列表**；
8. **未覆盖项**：明确标注“本次未检查/无法核实”，不编造。

同时输出一份 JSON（机器可读），供评估脚本和后续 UI 使用。

### 3.3 接口

v1 先做 CLI：

```text
python -m app.review.cli --repo <path> --base <sha> --head <sha> [--out <dir>]
```

跑通后再加 FastAPI 路由 `POST /release-review`。**不接聊天入口。**

---

## 4. 总体架构

```
START
  │
  ▼
scope（确定性：读 diff stat，决定检查项）
  │
  ├─► diff_analyst     → 变更事实（结构化）
  └─► doc_researcher   → 文档证据卡（RAG）
        （并行）
  │
  ▼
deterministic_checks
  - 配置键 vs 文档
  - 公共 API vs 文档
  - DB 迁移 vs 回滚手册
  - 是否碰测试
  - 依赖变更
  │
  ▼
verifier（证据/引用校验；缺口标注）
  │
  ▼
report_writer（Markdown + JSON）
  │
  ▼
END
```

v1.5 在并行阶段增加 `incident_historian`（历史事故 RAG）；v2 增加 `test_coverage` 与报告审批 HITL。

### 4.1 节点职责

| 节点 | 职责 | 输入 | 输出 | 边界 |
|---|---|---|---|---|
| `scope` | 读 diff stat，决定检查项 | diff 摘要 | `checks_to_run` | 纯规则，不调模型 |
| `diff_analyst` | 解析 diff、读上下文、提取变更事实 | base/head + 仓库 | `change_facts` | 不查文档、不判断风险 |
| `doc_researcher` | 检索规范/手册，产出证据卡 | 变更事实中的查询 | `doc_findings` | 不读 diff 细节、不写结论 |
| `deterministic_checks` | 规则检查一致性/缺口 | change_facts + doc_findings | `checks` | 不调模型 |
| `verifier` | 检查证据与引用 | risks + findings + checks | `verification` | 不改写、不生成 |
| `report_writer` | 组装报告 | 全部结构化状态 | `report_md` / `report_json` | 不引入新事实 |
| `incident_historian`（v1.5） | 检索历史事故 | 变更事实 | `incident_findings` | 不诊断、不归因 |

### 4.2 为什么这里用确定性 workflow

报告审查要的是**可重复、可审计**，不是自由探索：

- 同一个 commit 应产出同样的报告结构；
- 三条检查线可以并行，汇合后统一校验；
- 失败/缺口应标注，而不是让模型自由发挥；
- 评估可客观化：受影响文件召回、风险项召回/精确率、引用有效率。

这与被否决的“规则路由聊天”不同：这里任务本身就是流程化制品，workflow 是恰当选择。

---

## 5. 状态设计（ReviewState）

v1 新建 `ReviewState`，不复用聊天 `AgentState`；字段全部 `NotRequired`，方便节点只返回增量。

| 字段 | 含义 | 写入者 | reducer/说明 |
|---|---|---|---|
| `repo_path` | 仓库根目录 | 入口 | 启动时校验在允许目录内 |
| `base` / `head` | commit | 入口 | 只读 |
| `diff_stat` | 文件级摘要 | `scope` | 覆盖 |
| `checks_to_run` | 要执行的检查项 | `scope` | 覆盖 |
| `change_facts` | 结构化变更事实 | `diff_analyst` | 覆盖 |
| `doc_findings` | 文档证据卡 | `doc_researcher` | 覆盖 |
| `incident_findings` | 历史事故证据卡（v1.5） | `incident_historian` | 覆盖 |
| `checks` | 确定性检查结果 | `deterministic_checks` | 覆盖 |
| `risks` | 风险项 | v1 由 `report_writer` 生成；v2 可拆 `risk_builder` | 覆盖 |
| `verification` | 校验结果 | `verifier` | 覆盖 |
| `citations` | 归一化引用 | `report_writer` | 覆盖 |
| `coverage_gaps` | 未覆盖项 | `verifier` | 覆盖 |
| `report_md` | 报告正文 | `report_writer` | 覆盖 |
| `report_json` | 机器可读报告 | `report_writer` | 覆盖 |
| `timeline` | 节点轨迹 | 各节点 | `operator.add` |

### 5.1 核心数据类型

**ChangedFile / ChangeFacts**（示例字段）：

```text
changed_files: [{path, status, additions, deletions, language}]
symbols: [{file, name, kind, line_range, change: added|removed|modified}]
config_keys: [{file, key, old_value, new_value, line}]
migrations: [{file, revision, down_revision, operation: add|alter|drop}]
dependencies: [{file, name, old_version, new_version}]
tests_touched: [{file, test_name}]
```

**EvidenceCard**：

```text
{id, source: "doc"|"incident", locator: {document_id,title,page,heading_path},
 claim, evidence, verification: "reranked"|"direct_read"|"search_match", score, entity}
```

**RiskItem**：

```text
{id, title, severity: low|medium|high, rationale,
 evidence_ids: [...], suggested_tests: [...], rollout, rollback,
 verification_status: supported|unsupported|partial}
```

**CheckResult**：

```text
{id, kind: config|api|migration|test|dependency,
 status: pass|fail|unknown, detail, evidence_ids}
```

**约束**：证据卡与风险项都必须是结构化对象；专家不返回散文。引用由 `finalize` / `report_writer` 统一归一化。

---

## 6. 各模块详细说明

### 6.1 scope（确定性）

- 输入：`git diff --stat` / 文件列表。
- 决定检查项：
  - 有配置文件变更 → `config`；
  - 有公共 API/路由变更 → `api`；
  - 有 `alembic/versions/*` 或迁移目录 → `migration`；
  - 有测试文件变更 → `test`；
  - 有依赖文件变更 → `dependency`。
- 输出 `checks_to_run`；不调模型、不读文档。

### 6.2 diff_analyst

**职责**：把 diff 变成结构化变更事实，不判断风险。

- 使用只读工具：`git_diff`、`code_read_file`、`code_search`、`code_list_dir`；
- 大 diff 先按文件分批，优先处理非生成文件、非锁文件；
- 配置键检测：正则 + 解析（`config.py`、`.env.example`、YAML/JSON/TOML）；
- 迁移检测：路径 + revision 头解析；
- 测试检测：路径 glob + 变更符号；
- 输出 `change_facts`；LLM 只做归纳/补全，不允许编造文件或行号。

**预算**：最多读 N 个文件、M 行；超出时在 `coverage_gaps` 标注“未读完”。

### 6.3 doc_researcher

**职责**：根据变更事实生成检索 query，调用现有 RAG，返回证据卡。

- Query 示例：`"配置项 {key} 的要求"`、`"接口 {path} 的约定"`、`"数据库迁移回滚步骤"`；
- 复用 `search_knowledge` / hybrid + rerank；不重新实现检索；
- 只返回证据卡，不生成回答；
- 文档为空 → `status=empty`；检索异常 → `status=failed`，不阻断报告；
- ACL：使用内部文档集合，沿用现有 scope 过滤。

### 6.4 deterministic_checks

规则检查，不调模型：

1. **配置一致性**：变更的配置键是否在部署/配置文档中出现，默认值/约束是否冲突；
2. **API 一致性**：公开路由/函数签名变更是否有对应 API 文档更新；
3. **迁移一致性**：新增/修改迁移是否有回滚步骤、是否与部署手册冲突；
4. **测试缺口**：改了非测试代码但没碰测试；
5. **依赖变更**：依赖升级是否有兼容性说明。

每条检查输出 `pass|fail|unknown` + 证据卡 id；`unknown` 进入报告“未覆盖”。

### 6.5 verifier

**职责**：独立校验，不改写。

- 每条 `RiskItem` 的 `evidence_ids` 必须存在；
- 引用的文件/行号必须真实存在（读文件校验）；
- 引用的文档 chunk 必须存在（查库或证据卡）；
- 标注 `supported|unsupported|partial`；
- 未支撑的风险项保留，但报告标“未核实”，不删除；
- 检测同一 `entity` 的文档/代码冲突，标 `conflict`。

### 6.6 report_writer

- 按固定模板组装 `report_md` 与 `report_json`；
- 风险按严重度排序；
- 每条风险附证据、建议测试、灰度/回滚；
- 未覆盖项单列，不隐藏；
- 不引入新的文件/行号/页码；只能引用已有证据。

### 6.7 incident_historian（v1.5）

- 语料：复盘 Markdown、回滚记录、公开事故改编；
- 检索：按服务名、配置键、错误关键词、时间；
- 输出证据卡 + 相似度；不诊断根因；
- 报告中作为“历史相似变更”章节。

### 6.8 test_coverage（v2，可选）

- 解析覆盖率报告（XML/JSON），确定性输出覆盖缺口；
- 不调模型。

---

## 7. 图构建

### 7.1 v1 节点与边

```text
START → scope → (diff_analyst || doc_researcher) → deterministic_checks → verifier → report_writer → END
```

- 并行分支只写不同 state key，无合并冲突；
- `timeline` 用 `operator.add`；
- 不设置条件边；`scope` 通过 `checks_to_run` 控制后续执行；
- `doc_researcher` 在没有文档变更/文档库为空时返回 `empty`，不中断。

### 7.2 失败与降级

| 失败 | 行为 |
|---|---|
| `diff_analyst` 超时/异常 | `change_facts` 标 failed；报告仍生成，标注“变更分析不完整” |
| `doc_researcher` 异常 | `doc_findings=[]`，`status=failed`；报告标注“文档校验不可用” |
| 确定性检查规则缺失 | `unknown`，进入未覆盖项 |
| `verifier` 发现未支撑 | 风险项保留，标“未核实” |
| `report_writer` 异常 | 任务失败，输出错误日志；不输出半成品报告 |

**原则**：单点失败不阻断整份报告；失败必须可见，不伪造。

### 7.3 持久化

> 2026-12-07 更新：以下为审查 v1 的历史方案；当前按 D2 执行——`review_jobs` 入库、
> checkpointer 断点续跑、`job_id` 服务端 UUID、`thread_id = review:{job_id}`。
> 见 `docs/多Agent架构-v2.md` §3.5。

- ~~v1 不接 checkpointer；任务一次性执行，失败可重跑；~~
- 输出目录：`data/reviews/{job_id}/report.md`、`report.json`、`change_facts.json`；
- ~~`job_id` 可用时间戳 + base/head 短 sha；不写数据库。~~

---

## 8. 分阶段实施

> 2026-12-07 注：Phase 0~2 已完成，Phase 3（Verifier）暂缓；当前实际执行顺序为
> ADR-003 的 D2（入口 + job 持久化 + 进度流）→ D3（chat_kb），下面的 Phase
> 列表作为历史实施记录保留。

每个阶段结束都必须能独立运行、有测试、有演示输入。

### Phase 0：diff 提取器（纯函数）

- `git diff` 命令封装 + unified diff 解析；
- 输出 `ChangedFile`、配置键、迁移、测试、依赖；
- 不调模型、不连数据库；
- 单测覆盖：新增/删除/重命名/二进制/大文件/空 diff。

**验收**：给定两个 commit，输出稳定、可重复的结构化 JSON。

### Phase 1：最小报告链路

- 图：`scope → diff_analyst → report_writer`；
- `diff_analyst` 先用规则 + 可选小模型归纳；
- 报告只有变更摘要与风险占位，不接文档；
- 用假模型测试节点与图。

**验收**：真实仓库上跑出一个变更摘要报告；无文档也能完成。

### Phase 2：文档检索与一致性检查

- 接入 `doc_researcher`（复用 RAG）；
- 接入 `deterministic_checks`（配置/API/迁移/测试）；
- 报告出现“文档一致性”章节与证据卡。

**验收**：构造一个“配置改了但文档没改”的 PR，报告能标出冲突。

### Phase 3：Verifier 与引用

- 风险项结构化；`verifier` 校验证据与引用；
- 报告输出引用列表与未覆盖项；
- 不支持的主张标“未核实”。

**验收**：人为删掉一条证据，报告必须标 unsupported，而不是静默通过。

### Phase 4：历史事故（v1.5）

- 建立 5~10 篇复盘语料；
- `incident_historian` 并行接入；
- 报告增加“历史相似变更”。

**验收**：构造与某篇复盘相似的变更，能检索到并引用。

### Phase 5：评估与包装

- 10~20 个 PR 的人工标注评估集；
- 指标与消融实验（单 Agent vs 多 Agent）；
- README、架构文档、demo、STAR、项目 Q&A。

**验收**：能给出召回率、引用有效率、延迟/token 数据。

---

## 9. 测试与验证

### 9.1 单元测试（不连 DB、不调模型）

- diff 解析：新增/删除/重命名/二进制/大文件/空 diff；
- 配置键/迁移/测试/依赖识别；
- 确定性检查：每条规则的 pass/fail/unknown；
- `EvidenceCard` / `RiskItem` schema 校验；
- 引用校验：文件不存在、行号越界、chunk 不存在；
- 图：假节点/假模型下节点顺序与并行分支。

### 9.2 集成测试（真实 DB/RAG，假 LLM）

- 准备一个样例仓库 + 文档库；
- 跑完整图，断言报告章节齐全、引用可解析；
- 文档 RAG 异常时，报告标“文档校验不可用”，任务不崩；
- 不改动现有聊天测试。

### 9.3 评估集与指标

- 10~20 个 PR（真实或半合成），人工标注：
  - 受影响文件；
  - 应发现的风险项；
  - 应引用的文档。
- 指标：受影响文件召回率、风险项召回/精确率、引用有效率、延迟、token；
- 消融：同一批 PR 上对比“单 Agent 挂三工具”与“多 Agent + verifier”。

### 9.4 演示数据

- 3 个代表性 PR：配置变更、公共 API 变更、DB 迁移；
- 5~10 篇复盘（可用真实历史，如摘要泄漏修复；不足部分合成并标注）；
- 文档库可直接使用本项目 `docs/`（架构、部署、RAG 设计）。

---

## 10. 风险与降级

| 风险 | 缓解 |
|---|---|
| 大 diff 上下文爆掉 | 分批、只读被改文件附近、限制文件/行数；超出标未覆盖 |
| 文档库不足 | 明确“未覆盖”，不编造；先补 5~10 篇规范文档 |
| LLM 风险判断误报 | 报告定位为建议清单；verifier 要求逐条证据；人工确认 |
| 代码定位错误 | 复用沙箱；行号必须由真实读取校验 |
| RAG 不可用 | 文档节点返回 failed；报告标“文档校验不可用”，不阻断 |
| 模型成本 | 证据卡压缩上下文；抽取/分类用小模型；按文件批量处理 |
| 评估主观 | 预先定义 rubric；先人工标注 10 个 PR |
| 范围蔓延 | v1 非目标清单写死；聊天、自动改码、三语言都延后 |
| 与现有聊天回归 | 新模块 `app/review/`；不碰聊天路由与 RAG 代码 |

---

## 11. 可观测性与包装

### 11.1 可观测性

- `timeline`：每个节点的开始/结束、耗时、输入摘要、输出计数；
- 指标：每节点耗时、token、证据卡数、风险项数、未覆盖数；
- 现有 LangSmith tracing 可选开启；不引入新依赖作为 v1 阻塞项。

### 11.2 包装（借 smart-cs 的文档组织，不借代码）

- `README`：项目定位、架构图、角色表、快速开始、演示输出；
- `docs/release-review/architecture.md`：图 + state 契约；
- `docs/release-review/demo.md`：一个真实 PR 的输入/输出；
- `docs/interview/`：STAR、项目 Q&A、指标、消融实验；
- **不要**复制 smart-cs 的 RAG/Agent 实现：其 Python 版 RAG 是哈希随机向量，图是串行 workflow，且有多处死代码/未接线。

---

## 12. 交接与阅读顺序

1. 架构总览先读 `docs/ADR-003-双入口与双知识库.md` 与 `docs/多Agent架构-v2.md`；
2. 再读 `docs/ADR-002-场景转向-发布风险审查.md`（为什么转）；
3. 本文件只覆盖审查 workflow：§0~§5 是目标、架构与状态，§8 的 Phase 0~5 是历史
   实施记录；当前下一步按 ADR-003 的 D2/D3 执行；
4. RAG 细节与环境看 `docs/HANDOFF-2026-12-03.md`；
5. 旧聊天多 Agent 设计看 `docs/archive/多Agent聊天方案-已暂停-2026-12-04.md`。

**必须保护的不变量**：

- 现有聊天、SSE、暂停/恢复、HITL 不能回归；
- 文档检索的 global/private 权限不能绕过；
- 代码工具只读且限制在仓库根目录；
- v1 不新增数据库迁移；
- 报告中的文件/行号/页码必须可验证，不能编造。

**下一步**：审查 workflow 已到 v1；当前优先 D2（入口 + 进度流 + 报告落盘），
契约见 `docs/多Agent架构-v2.md` §7。