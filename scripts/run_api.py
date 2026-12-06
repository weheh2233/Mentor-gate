"""在 Windows 上启动 FastAPI（显式 Selector 事件循环）。

直接 `uvicorn app.api:app` 时，psycopg 的异步连接池可能拿到
ProactorEventLoop 并反复报错；这里在创建事件循环前固定为 Selector。

示例：
    python scripts/run_api.py --port 8002 --repo-parent D:/Pycharm/Pycharm_Projects
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--repo-parent", default="",
        help="设置 AGENT_CODE_REPO_PARENT（用户仓库必须位于该目录下）",
    )
    args = parser.parse_args()

    if args.repo_parent:
        os.environ["AGENT_CODE_REPO_PARENT"] = args.repo_parent

    import uvicorn

    config = uvicorn.Config(
        "app.api:app", host=args.host, port=args.port,
        loop="asyncio", log_level="info",
    )
    server = uvicorn.Server(config)

    async def serve() -> None:
        await server.serve()

    if sys.platform == "win32" and sys.version_info >= (3, 12):
        asyncio.run(serve(), loop_factory=asyncio.SelectorEventLoop)
    else:
        # 老版本 Python 没有 loop_factory，用 policy 兜底。
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        asyncio.run(serve())


if __name__ == "__main__":
    main()