"""scope：决定哪些确定性检查要跑。

确定性检查是纯函数、几乎零成本，所以这里采用召回优先：
只要有文件变更就全跑，由每条检查自己返回 pass / unknown。
真正的成本闸门留给后续 doc_researcher 这类需要检索或模型的节点。
"""

from __future__ import annotations

from typing import Any, Literal

CheckKind = Literal["config", "api", "migration", "test", "dependency"]

# 输出顺序固定；决定报告里检查项的顺序
CHECKS_ORDER: tuple[CheckKind, ...] = (
    "config", "api", "migration", "test", "dependency",
)


def decide_checks(facts: dict[str, Any]) -> tuple[CheckKind, ...]:
    """输入是 ChangeFacts.to_dict()；空变更不跑任何检查。"""
    if not facts.get("files"):
        return ()
    return CHECKS_ORDER