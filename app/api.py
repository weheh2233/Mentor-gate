"""FastAPI 应用装配入口。

这里只负责：创建 app、启动/关闭连接池、注册路由与全局异常处理。
业务逻辑在 services/，接口在 routers/，请求/响应模型在 schemas/。
"""

import asyncio
import logging
import sys
from contextlib import asynccontextmanager

# Windows 默认 ProactorEventLoop 不被 psycopg 异步连接池支持。
# 必须在 FastAPI 创建事件循环前切到 Selector，否则 lifespan 建池会 PoolTimeout。
# tests/conftest.py 里有同样处理；直接 uvicorn 启动时没有那层测试配置。
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse

from app.agents.bot import get_agent
from app.config import settings
from app.mcp import load_mcp_tools
from app.memory.long_term import store_context
from app.memory.short_term import async_checkpointer_context, checkpointer_context
from app.rag.worker import start_worker_thread, stop_worker_thread
from app.review.jobs.runner import start_review_workers, stop_review_workers
from app.routers import (
    auth,
    chat,
    conversations,
    documents,
    personas,
    reviews,
)
from app.routers import (
    settings as settings_router,
)
from app.runtime.chat_streams import ChatStreamRegistry

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # MCP 工具只能在异步环境加载；单个服务失败返回空列表，不阻塞启动。
    mcp_tools = await load_mcp_tools()
    app.state.mcp_tools = mcp_tools

    # RAG worker 默认独立进程运行；开发时可用 RAG_WORKER_ENABLED=true 进程内启动。
    worker_stop = worker_thread = None
    if settings.rag_worker_enabled:
        worker_stop, worker_thread = start_worker_thread(
            settings.rag_worker_poll_interval
        )

    # 连接池在应用启动时建立，关闭时释放，绝不能放在请求里
    try:
        with checkpointer_context() as checkpointer, store_context() as store:
            async with async_checkpointer_context() as async_checkpointer:
                review_stop, review_tasks = start_review_workers(
                    checkpointer=async_checkpointer
                )
                try:
                    # 注册同步连接 saver 的 agent 和异步 saver 的 agent
                    app.state.agent = get_agent(checkpointer, store, extra_tools=mcp_tools)
                    app.state.async_agent = get_agent(
                        async_checkpointer, store, async_mode=True, extra_tools=mcp_tools
                    )
                    yield
                finally:
                    await stop_review_workers(review_stop, review_tasks)
    finally:
        # 先停 worker，避免关闭连接池后它还在取任务
        if worker_stop is not None and worker_thread is not None:
            stop_worker_thread(worker_stop, worker_thread)


app = FastAPI(title="AI-bot", lifespan=lifespan)
app.state.chat_streams = ChatStreamRegistry()
app.include_router(auth.router)
app.include_router(documents.router)
app.include_router(settings_router.router)
app.include_router(personas.router)
app.include_router(conversations.router)
app.include_router(reviews.router)
app.include_router(chat.router)


@app.exception_handler(RequestValidationError)
async def safe_validation_error(request: Request, exc: RequestValidationError):
    # 默认 422 会带 input；设置页包含 Key/密码，不能原样回显请求体。
    errors = [{"loc": error["loc"], "msg": error["msg"], "type": error["type"]}
              for error in exc.errors()]
    return JSONResponse({"detail": "请求参数不正确，请检查字段内容", "errors": errors}, 422)


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url="/docs")


@app.get("/health")
def health():
    return {"status": "ok"}