# AI-bot 配置项参考

配置通过 `app/config.py` 的 `Settings` 读取，启动时 `load_dotenv()` 加载 `.env`。
布尔值接受 `1/true/yes/on`；`MAX_UPLOAD_BYTES` 支持 `5MB`、`20971520`、`20 * 1024 * 1024` 三种写法。

## 模型与认证

| 配置键 | 环境变量 | 默认值 | 说明 |
|---|---|---|---|
| `deepseek_api_key` | `DEEPSEEK_API_KEY` | 空 | 聊天/agent 主模型 Key，敏感 |
| `deepseek_base_url` | `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | OpenAI 兼容 Base URL |
| `deepseek_model` | `DEEPSEEK_MODEL` | `deepseek-flash` | 主模型名 |
| `model_settings_encryption_key` | `MODEL_SETTINGS_ENCRYPTION_KEY` | 空 | 加密用户个人模型 Key，不得与 JWT 密钥混用，敏感 |
| `embedding_model_api_key` | `DASHSCOPE_API_KEY` | 无默认 | DashScope embedding Key，敏感 |
| `embedding_model_base_url` | `DASHSCOPE_BASE_URL` | 无默认 | DashScope Base URL |
| `zhipuai_api_key` | `ZHIPUAI_API_KEY` | 空 | 可选第三方 Key，敏感 |
| `database_url` | `DATABASE_URL` | 无默认 | Postgres 连接串，敏感 |

## 上传与多模态

| 配置键 | 环境变量 | 默认值 | 说明 |
|---|---|---|---|
| `max_upload_bytes` | `MAX_UPLOAD_BYTES` | `5MB` | 单文件上传上限，超限返回 413 |
| `max_images_per_request` | `MAX_IMAGES_PER_REQUEST` | `5` | 每轮图片上限 |
| `max_images_per_thread` | `MAX_IMAGES_PER_THREAD` | `20` | 单会话图片上限 |

## Agent / CodeScout

| 配置键 | 环境变量 | 默认值 | 说明 |
|---|---|---|---|
| `code_repo_root` | `AGENT_CODE_REPO_ROOT` | 空 | 旧版全局仓库根目录；未配置 `code_repo_parent` 时作为回退 |
| `code_repo_parent` | `AGENT_CODE_REPO_PARENT` | 空 | 账号绑定仓库必须位于该目录下；为空时回退到 `code_repo_root` |
| `scout_model` | `AGENT_SCOUT_MODEL` | 空 | Scout 专用模型，空则回落主模型 |
| `verify_enabled` | `AGENT_VERIFY_ENABLED` | `false` | Critic 审核开关 |
| `max_revisions` | `AGENT_MAX_REVISIONS` | `1` | Critic 不通过时最大修订次数 |

## RAG 入库

| 配置键 | 环境变量 | 默认值 | 说明 |
|---|---|---|---|
| `rag_data_dir` | `RAG_DATA_DIR` | `data/rag` | 原始上传文件存储根目录 |
| `rag_worker_enabled` | `RAG_WORKER_ENABLED` | `false` | 是否在 FastAPI 进程内启动 worker；正式环境用独立进程 |
| `rag_worker_poll_interval` | `RAG_WORKER_POLL_INTERVAL` | `2.0` | worker 空队列轮询间隔（秒） |
| `mineru_api_url` | `MINERU_API_URL` | `http://127.0.0.1:8001` | MinerU V1 Tasks API 地址 |
| `mineru_api_timeout` | `MINERU_API_TIMEOUT` | `300` | 单份文档解析超时（秒） |
| `mineru_tier` | `MINERU_TIER` | `basic` | 解析档位：flash/basic/standard/advanced |
| `mineru_api_key` | `MINERU_API_KEY` | 空 | MinerU 开启鉴权时填写，敏感 |

## 检索重排

| 配置键 | 环境变量 | 默认值 | 说明 |
|---|---|---|---|
| `rag_rerank_enabled` | `RAG_RERANK_ENABLED` | `true` | 是否启用 rerank；失败自动回退 RRF |
| `rag_rerank_model` | `RAG_RERANK_MODEL` | `gte-rerank-v2` | DashScope rerank 模型 |
| `rag_rerank_timeout` | `RAG_RERANK_TIMEOUT` | `20` | rerank 调用超时（秒） |

## 审查 CLI 参数（不是环境变量）

```text
[--repo <path>] --base <sha> --head <sha>
[--out <dir>] [--no-llm] [--user-id <owner_id>]
```

- 不传 `--repo` 时，CLI 读取 `--user-id` 在 `/settings/repo` 绑定的仓库；
- `--user-id` 同时用于文档检索 ACL：0 只检索 global 文档，真实审查应传仓库 owner 账号。

## 变更要求

新增或修改配置键时：

1. 同步更新本文件；
2. 同步 `.env.example`；
3. 说明默认值变化对现有部署的影响；
4. 敏感配置不得写入代码、日志或示例真实值。