# AI-bot 部署与运行手册

## 环境要求

- Python 3.11 ~ 3.13；
- PostgreSQL 16 + pgvector（容器名 `ai-bot-postgres`）；
- MinerU API 常驻 `127.0.0.1:8001`；
- DashScope Key（embedding + rerank）；
- DeepSeek Key（聊天/agent）。

## 首次部署

1. 创建 `.env`，按《配置项参考》填写（不要提交真实值）；
   账号绑定仓库前需要设置 `AGENT_CODE_REPO_PARENT`（允许的仓库父目录）；
2. 启动数据库：

   ```bash
   docker compose up -d db
   ```

3. 执行迁移：

   ```powershell
   .\.venv\Scripts\python.exe -m alembic upgrade head
   ```

   `ai_bot` 当前 head 为 `0003_phase_c`。**不要对 `ai_bot_demo` 执行新迁移。**

4. 启动 MinerU（已有实例时不要重复启动）：

   ```powershell
   $env:MINERU_HOME = "E:\MinicondaData\ai-cache\mineru-home"
   $env:MINERU_MODEL_SOURCE = "modelscope"
   & "E:\MinicondaData\envs\mineru\Scripts\mineru-api.exe" --host 127.0.0.1 --port 8001 --tier basic
   ```

5. 启动 RAG worker（独立进程）：

   ```powershell
   .\.venv\Scripts\python.exe -m app.rag.worker
   # 或清空队列即退：
   .\.venv\Scripts\python.exe -m app.rag.worker --once
   ```

6. 为账号绑定仓库（示例）：

   ```powershell
   # PUT /settings/repo  {"path": "D:/repos/team-a/ai-bot", "name": "AI-bot"}
   ```

   绑定后审查 CLI 可以不传 `--repo`，直接使用账号仓库。

7. 启动后端：

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.api:app --host 0.0.0.0 --port 8000
   ```

## 健康检查

```powershell
.\.venv\Scripts\python.exe -m alembic current
curl.exe http://127.0.0.1:8001/v1/health
curl.exe http://127.0.0.1:8000/docs
```

## 发布顺序

1. 备份数据库；
2. `alembic upgrade head`（仅 `ai_bot`）；
3. 发布后端；
4. 确认 worker 正在消费；
5. 观察上传、检索、聊天接口。

## 回滚

1. 停止 worker，避免回滚期间继续消费；
2. 应用回滚到上一版本；
3. 数据库：

   ```powershell
   .\.venv\Scripts\python.exe -m alembic downgrade -1
   ```

   注意：`0003_phase_c` 降级会删除 `search_tsv`、`search_text` 和 `embedding_cache`；`0002_phase_b` 降级会移除父子块字段。回滚前确认数据影响。

## 常见故障

| 现象 | 原因 | 处理 |
|---|---|---|
| 启动时 psycopg PoolTimeout | Windows ProactorEventLoop | 使用 SelectorEventLoop（`app/api.py` 已处理） |
| MinerU 报 Upload directory is already owned | 启动了第二个实例 | 关闭多余实例，复用 8001 |
| 上传一直 pending | worker 未启动 | 启动 `app.rag.worker` |
| 检索无结果 | 文档未 ready / embedding Key 缺失 | 查文档状态与 DashScope 配置 |
| rerank 失败 | DashScope 限流或超时 | 自动回退 RRF，检查 Key 与网络 |