# AI-bot 测试说明

## 测试分层

| 目录 | 依赖 | 内容 |
|---|---|---|
| `unit_tests/` | 不连数据库、不调外部服务 | 路由、工具、沙箱、切块、diff 提取、检查、报告、agent 假实现 |
| `tests/` | Postgres；部分用例依赖 MinerU | RAG 入库、检索、缓存、reindex、聊天流式等集成 |

## 常用命令

```powershell
# 基础单测（不依赖 DB/服务）
.\.venv\Scripts\python.exe -m pytest unit_tests -q

# RAG 集成（需要 Postgres + mineru-api）
.\.venv\Scripts\python.exe -m pytest tests/test_rag.py -q

# Phase C 相关（真实 DB；embedding 用假客户端）
.\.venv\Scripts\python.exe -m pytest unit_tests/test_indexer.py tests/test_indexer_cache.py tests/test_search_text.py tests/test_reindex.py -q

# Phase D/F 检索测试
.\.venv\Scripts\python.exe -m pytest unit_tests/test_rrf.py unit_tests/test_reranker.py tests/test_lexical.py tests/test_hybrid.py -q

# 检索评估（调用 embedding + rerank API）
.\.venv\Scripts\python.exe -m scripts.eval_retrieval
```

## 审查模块测试

```powershell
.\.venv\Scripts\python.exe -m pytest ^
  unit_tests/test_diff_parser.py ^
  unit_tests/test_review_types.py ^
  unit_tests/test_review_detectors.py ^
  unit_tests/test_review_extractor.py ^
  unit_tests/test_review_paths.py ^
  unit_tests/test_review_scope.py ^
  unit_tests/test_review_checks.py ^
  unit_tests/test_review_render.py ^
  unit_tests/test_review_tools.py ^
  unit_tests/test_review_analyst.py ^
  unit_tests/test_review_docs.py ^
  unit_tests/test_review_doc_researcher.py ^
  unit_tests/test_review_graph.py ^
  unit_tests/test_review_report.py ^
  unit_tests/test_review_cli.py -q
```

## 测试基础设施

- Windows 下 psycopg 异步池不支持 ProactorEventLoop，`tests/conftest.py` 与 `app/api.py` 已切换 Selector 策略；
- 测试 upload fixture 会同步 `drain_once()`，不依赖后台 worker；
- MinerU 用例要求 `127.0.0.1:8001` 已运行，不要重复启动第二个实例；
- 审查模块测试用假 agent 工厂、假 searcher、假 session，不访问网络和数据库。

## 新增测试要求

- 新增确定性检查：至少覆盖命中、未命中、文档覆盖/未覆盖三类；
- 新增 LLM 节点：注入假 agent/模型，覆盖成功、解析失败、异常降级；
- 修复 bug：先写复现用例，再修复；
- 不在单测中调用真实模型或真实 RAG API。