"""发布风险审查：结构化变更事实的数据模型。

只放数据类型和序列化，不做任何 IO：
- 上游（diff 解析器 / 检测器）生产这些对象；
- 下游（diff_analyst / verifier / report_writer）消费它们。

字段和 JSON 形状要稳定，评估脚本才能跨版本比较。因此：
- 模型全部 frozen，构造后不改；
- ChangeFacts.to_dict() 负责固定排序，保证同一输入产出同样的 JSON。

类型风格（全模块统一）：
- 内部值对象（ChangeFacts / CheckResult / EvidenceCard）用 frozen dataclass：
  数据由我们自己的代码从已校验来源构造，state 里最终转 dict；
- 外部输入与模型输出（FastAPI schema、未来的 RiskItem）在边界处用 pydantic：
  不可信数据需要 model_validate 和 JSON Schema。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

# 文件级变更状态；v1 不检测 copy，故不含 "copied"。
Status = Literal["added", "modified", "deleted", "renamed"]
# 符号的新增/删除方向。
Change = Literal["added", "removed"]
# 无法完整分析的原因，统一进 ChangeFacts.gaps，报告里要显示。
GapKind = Literal["truncated", "binary", "unreadable", "ambiguous"]

# ChangeFacts               一次审查的总原料
# ├── ChangedFile[]         每个文件一行摘要（路径、状态、增删数、语言）
# ├── SymbolChange[]        新增/删除了哪些函数、类
# ├── ConfigKeyChange[]     哪些配置键变了
# ├── MigrationChange[]     迁移文件及其 revision/操作
# ├── DependencyChange[]    依赖版本变化
# ├── TestTouch[]           碰了哪些测试文件、新增哪些用例
# └── Gap[]                 “没覆盖到”的部分

@dataclass(frozen=True)
class ChangedFile:
    """一个被改动文件的摘要。

    additions/deletions 为 None 表示无法统计（如二进制文件）。
    old_path 只在重命名时出现。
    """

    path: str
    status: Status
    language: str
    old_path: str | None = None
    additions: int | None = None
    deletions: int | None = None
    is_binary: bool = False
    is_lockfile: bool = False


@dataclass(frozen=True)
class HunkLine:
    """diff 中的一行，保存新旧两侧行号，供引用定位使用。"""

    kind: Literal["context", "add", "del"]
    text: str  # 已去掉行首的 "+" / "-" / " " 前缀
    old_line: int | None
    new_line: int | None


@dataclass(frozen=True)
class Hunk:
    """一段连续的 diff 变更块，对应一个 @@ 头。"""

    old_start: int
    old_len: int
    new_start: int
    new_len: int
    section: str  # @@ 头末尾的上下文文本（通常是函数名），可能为空
    lines: tuple[HunkLine, ...]


@dataclass(frozen=True)
class FileDiff:
    """单个文件的完整 diff：摘要 + 变更块。"""

    changed: ChangedFile
    hunks: tuple[Hunk, ...] = ()


@dataclass(frozen=True)
class SymbolChange:
    """新增或删除的函数/类。

    line 为变更侧行号：added 用新行号，removed 用旧行号。
    """

    file: str
    name: str
    kind: Literal["function", "class"]
    line: int | None
    change: Change


@dataclass(frozen=True)
class ConfigKeyChange:
    """配置键变化候选，带定位行号。"""

    file: str
    key: str
    line: int | None
    old_value: str | None = None
    new_value: str | None = None


@dataclass(frozen=True)
class MigrationChange:
    """数据库迁移文件的变化，以及从代码里提取到的迁移元信息。

    tool 标识迁移框架（alembic / django / sql / prisma）；
    revision、down_revision 目前只有 alembic 能填，其他框架为 None。
    """

    file: str
    change: Status
    tool: str = "unknown"
    revision: str | None = None
    down_revision: str | None = None
    operations: tuple[str, ...] = ()


@dataclass(frozen=True)
class DependencyChange:
    """依赖版本变化；old/new 为 None 表示新增或删除。"""

    file: str
    name: str
    old_version: str | None = None
    new_version: str | None = None


@dataclass(frozen=True)
class TestTouch:
    """被改动的测试文件，以及新增的测试用例名。"""

    # 类名以 Test 开头，告诉 pytest 不要把它当测试类收集
    __test__ = False

    file: str
    test_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class Gap:
    """本次分析未覆盖的部分；报告必须原样展示，不能隐藏。"""

    kind: GapKind
    detail: str


# 确定性检查的三种结论：通过 / 未通过 / 需人工确认
CheckStatus = Literal["pass", "fail", "unknown"]


@dataclass(frozen=True)
class CheckResult:
    """一条确定性检查的结论。

    detail 给人看；evidence 是 file:line 或文件路径，用于追溯。
    """

    kind: str
    status: CheckStatus
    detail: str
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvidenceCard:
    """文档证据卡：agent 选了哪条检索结果，以及它支撑哪个变更实体。

    内容、页码、heading 全部来自检索结果，不让模型自己写。
    """

    id: str
    source: str                     # "doc"（v1.5 再加 "incident"）
    entity: str                     # config:timeout / api:... / migration / dependency:...
    query: str
    document_id: int
    title: str | None = None
    heading_path: tuple[str, ...] = ()
    page: int | None = None
    page_end: int | None = None
    content: str = ""
    score: float | None = None
    # 证据来源：global（团队规范）/ private（项目文档）
    scope: str = "unknown"


@dataclass(frozen=True)
class ChangeFacts:
    """一次 diff 分析的最终产物，也是 Phase 0 的唯一对外交付。"""

    base: str  # 解析后的完整 SHA
    head: str
    files: tuple[ChangedFile, ...] = ()
    symbols: tuple[SymbolChange, ...] = ()
    config_keys: tuple[ConfigKeyChange, ...] = ()
    migrations: tuple[MigrationChange, ...] = ()
    dependencies: tuple[DependencyChange, ...] = ()
    tests_touched: tuple[TestTouch, ...] = ()
    gaps: tuple[Gap, ...] = ()
    merge_base: str | None = None  # 实际使用的 merge-base SHA
    schema_version: int = 1

    def to_dict(self) -> dict[str, Any]:
        """转成 JSON 友好的 dict，并对所有列表排序。

        排序放在这里而不是构造时，保证调用方随便传什么顺序，
        序列化结果都一致。
        """
        data = asdict(self)
        # asdict 保留 tuple，先统一转成 list，再做固定排序。
        for key in ("files", "symbols", "config_keys", "migrations",
                    "dependencies", "tests_touched", "gaps"):
            data[key] = list(data[key])
        # 嵌套的 tuple 也转成 list，保证直接访问 dict 时也是 JSON 形状
        for m in data["migrations"]:
            m["operations"] = list(m["operations"])
        for t in data["tests_touched"]:
            t["test_names"] = list(t["test_names"])

        data["files"].sort(key=lambda f: f["path"])
        data["symbols"].sort(key=lambda s: (s["file"], s["line"] or 0, s["name"]))
        data["config_keys"].sort(key=lambda c: (c["file"], c["line"] or 0, c["key"]))
        data["migrations"].sort(key=lambda m: m["file"])
        data["dependencies"].sort(key=lambda d: (d["file"], d["name"]))
        data["tests_touched"].sort(key=lambda t: t["file"])
        data["gaps"].sort(key=lambda g: (g["kind"], g["detail"]))

        # 汇总数字，供 scope 和报告摘要直接使用。
        data["totals"] = {
            "files": len(self.files),
            "additions": sum(f.additions or 0 for f in self.files),
            "deletions": sum(f.deletions or 0 for f in self.files),
            "binary_files": sum(1 for f in self.files if f.is_binary),
        }
        return data