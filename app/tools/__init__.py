from app.tools.git_tools import git_log, git_show
from app.tools.memory_tools import get_user_memories, save_user_memory
from app.tools.rag_tools import search_knowledge_base
from app.tools.review_tools import get_review_status, release_review
from app.tools.time_tools import get_current_time
from app.tools.web_tools import fetch_webpage, web_search

# 本地工具在导入时即可确定；MCP 工具是异步加载的，见 app.mcp.load_mcp_tools，
# 由应用启动时（或 CLI 启动时）加载后通过 get_agent(extra_tools=...) 注入。
tools = [
    get_current_time,
    save_user_memory,
    get_user_memories,
    web_search,
    fetch_webpage,
    search_knowledge_base,
    release_review,
    get_review_status,
    git_log,
    git_show,
]