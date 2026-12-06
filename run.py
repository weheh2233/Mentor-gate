"""本地/服务器统一的启动入口。

不要再用 `python -m uvicorn app.api:app`：
uvicorn 0.54 在 Windows 上会通过 loop_factory 显式创建 ProactorEventLoop，
绕过了 asyncio 的 event loop policy，psycopg 的异步连接池不兼容它，
应用会卡在建池阶段。这里显式指定 SelectorEventLoop 来规避。
"""

import sys

import uvicorn

if __name__ == "__main__":
    # 关键点：uvicorn 的 --loop asyncio 在 Windows 上仍会选 Proactor，
    # 必须用 "模块:属性" 的形式直接指定事件循环类，它才会原样使用。
    loop = "asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto"

    uvicorn.run(
        "app.api:app",  # 用字符串形式，reload=True 时子进程也能正确导入
        host="127.0.0.1",
        port=8000,
        loop=loop,
        # reload=True,  # 需要热重载时打开；Config 会随子进程一起继承 loop 设置
    )
