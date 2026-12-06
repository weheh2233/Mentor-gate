import ast
import os

from dotenv import load_dotenv

load_dotenv()


def _eval_size_expr(node: ast.AST) -> float:
    """安全求值只含数字常量与乘法的表达式（如 20 * 1024 * 1024），不执行任意代码。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        return _eval_size_expr(node.left) * _eval_size_expr(node.right)
    raise ValueError("MAX_UPLOAD_BYTES 表达式只支持数字和乘法")


def _parse_size(value: str) -> int:
    """解析上传大小上限，支持 '20971520' / '20MB' / '20 * 1024 * 1024' 三种写法。"""
    s = value.strip()
    upper = s.upper()
    for suffix, mul in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if upper.endswith(suffix):
            return int(float(s[: -len(suffix)].strip()) * mul)
    return int(_eval_size_expr(ast.parse(s, mode="eval").body))


class Settings:
    deepseek_api_key: str = os.getenv("DEEPSEEK_API_KEY", "")
    deepseek_base_url: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    deepseek_model: str = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
    # 只在服务器保存，用于加密数据库里的个人 API Key；不要和 JWT 密钥混用。
    model_settings_encryption_key: str = os.getenv("MODEL_SETTINGS_ENCRYPTION_KEY", "")
    embedding_model_api_key:str=os.getenv("DASHSCOPE_API_KEY")
    embedding_model_base_url:str=os.getenv("DASHSCOPE_BASE_URL")
    zhipuai_api_key: str = os.getenv("ZHIPUAI_API_KEY", "")
    database_url :str= os.getenv("DATABASE_URL")
    max_upload_bytes: int = _parse_size(os.getenv("MAX_UPLOAD_BYTES", "5MB"))
    max_images_per_request: int = int(os.getenv("MAX_IMAGES_PER_REQUEST", "5"))
    max_images_per_thread: int = int(os.getenv("MAX_IMAGES_PER_THREAD", "20"))

    # --- 多 Agent ---
    # CodeScout 可访问的本地仓库根目录；为空表示未配置，代码类问题应提示管理员配置。
    code_repo_root: str = os.getenv("AGENT_CODE_REPO_ROOT", "")
    # 允许用户绑定自己仓库的父目录；用户配置的 repo_path 必须位于该目录下。
    # 为空时回落到 code_repo_root，兼容旧的单仓库部署。
    code_repo_parent: str = os.getenv("AGENT_CODE_REPO_PARENT", "")
    # Scout 单独模型；为空则回落到主模型。Scout 任务是机械定位，通常用小模型即可。
    scout_model: str = os.getenv("AGENT_SCOUT_MODEL", "")
    # Critic 审核开关：默认关，避免学习阶段额外的 token 与延迟。
    verify_enabled: bool = os.getenv("AGENT_VERIFY_ENABLED", "false").strip().lower() in {
        "1", "true", "yes", "on",
    }
    # Critic 不通过时最多修订次数。
    max_revisions: int = int(os.getenv("AGENT_MAX_REVISIONS", "1"))

    # --- 企业级 RAG 入库 ---
    # 原始上传文件的存储根目录；相对路径按项目根目录解析。
    rag_data_dir: str = os.getenv("RAG_DATA_DIR", "data/rag")
    # 是否在 FastAPI 进程内启动 worker。
    # 默认关：正式运行用独立进程 `python -m app.rag.worker`，避免多实例重复消费。
    rag_worker_enabled: bool = os.getenv(
        "RAG_WORKER_ENABLED", "false"
    ).strip().lower() in {"1", "true", "yes", "on"}
    # worker 空队列时的轮询间隔（秒）。
    rag_worker_poll_interval: float = float(
        os.getenv("RAG_WORKER_POLL_INTERVAL", "2.0")
    )
    # MinerU 常驻服务地址（V1 Tasks API）；解析在独立 conda 环境运行，项目 venv 不装 mineru。
    mineru_api_url: str = os.getenv("MINERU_API_URL", "http://127.0.0.1:8001")
    # 单份文档解析超时（秒）；basic 档 4 页扫描件约 68 秒，留足余量。
    mineru_api_timeout: float = float(os.getenv("MINERU_API_TIMEOUT", "300"))
    # PDF/图片解析档位：flash / basic / standard / advanced。
    mineru_tier: str = os.getenv("MINERU_TIER", "basic")
    # mineru-api 启动时如果配置了 --api-key，这里填同一个值；默认空表示不鉴权。
    mineru_api_key: str = os.getenv("MINERU_API_KEY", "")

    # --- 检索重排 ---
    # 默认开启；调用失败时检索回退 RRF 顺序，不阻断问答。
    rag_rerank_enabled: bool = os.getenv(
        "RAG_RERANK_ENABLED", "true"
    ).strip().lower() in {"1", "true", "yes", "on"}
    rag_rerank_model: str = os.getenv("RAG_RERANK_MODEL", "gte-rerank-v2")
    rag_rerank_timeout: float = float(os.getenv("RAG_RERANK_TIMEOUT", "20"))


settings = Settings()


