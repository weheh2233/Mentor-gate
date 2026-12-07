"""审查图的运行时上下文。

invocation-scoped：属于“这次调用是谁发起的”，不是报告数据，
所以不进 ReviewState、不落盘到 change_facts。

产品前提（v1）：一个账号 = 一个代码仓库/项目，1 对 1。
因此 user_id 同时是“谁在发起审查”和“该项目的私有文档命名空间”；
文档检索会返回 global（团队公有）+ 该 user_id 的 private（项目文档）。
如果以后一个账号对应多个仓库，再引入 project_id，不要提前加。

CLI / 未来的 FastAPI 路由负责构造；节点通过 Runtime[ReviewContext] 读取。
"""

from __future__ import annotations

from pydantic import BaseModel


class ReviewContext(BaseModel):
    # 文档检索 ACL：0 只检索 global 文档；
    # 传具体用户 id 时额外包含该用户的私有文档。
    user_id: int = 0