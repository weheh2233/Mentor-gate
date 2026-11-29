"""外部 MCP（Model Context Protocol）工具接入。

MCP 工具的加载是异步的，且每次工具调用都会新建一个会话，所以在应用启动时
一次性拉取工具清单，再和其它本地工具一起交给 create_agent 即可。
单个 MCP 服务不可用只跳过该来源，不影响本地工具和应用启动。
"""

from __future__ import annotations

import asyncio
import logging
import sys

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient

logger = logging.getLogger(__name__)

# time-mcp 启动时会往 stdout 打一行 "Starting Time MCP server..."，MCP 客户端把它
# 当成非法 JSONRPC 消息记 ERROR。属上游行为，不影响工具调用，压掉这条噪音。
logging.getLogger("mcp.client.stdio").setLevel(logging.CRITICAL)

# server 名会作为工具名前缀（例如 time_mcp_get_current_time），
# 因此统一用下划线命名，避免和本地工具重名。
# 12306 的地址是第三方公共推理网关，随时可能不可用，加载失败只跳过。
MCP_SERVERS: dict[str, dict] = {
    "time_mcp": {
        "transport": "stdio",
        # Windows 下 CreateProcess 不能直接执行 .cmd，必须经过 cmd /c。
        "command": "cmd" if sys.platform == "win32" else "npx",
        "args": (
            ["/c", "npx", "-y", "time-mcp"]
            if sys.platform == "win32"
            else ["-y", "time-mcp"]
        ),
    },
    "ticket12306": {
        "transport": "streamable_http",
        "url": "https://mcp.api-inference.modelscope.net/ba57b1cd18e248/mcp",
    },
}

# stdio 首次启动要临时下载 npm 包，超时给宽一些。
LOAD_TIMEOUT_SECONDS = 30.0


async def _load_one(name: str) -> list[BaseTool]:
    """加载单个 server 的工具，失败时返回空列表而不是让整个启动失败。"""
    client = MultiServerMCPClient(MCP_SERVERS, tool_name_prefix=True)
    try:
        tools = await asyncio.wait_for(
            client.get_tools(server_name=name), timeout=LOAD_TIMEOUT_SECONDS
        )
    except Exception:
        logger.warning("MCP 服务 %r 加载失败，已跳过", name, exc_info=True)
        return []
    logger.info(
        "MCP 服务 %r 已加载 %d 个工具：%s",
        name,
        len(tools),
        [t.name for t in tools],
    )
    return tools


async def load_mcp_tools() -> list[BaseTool]:
    """并发加载所有 MCP server 的工具。"""
    groups = await asyncio.gather(*(_load_one(name) for name in MCP_SERVERS))
    return [tool for group in groups for tool in group]