"""基于 FileDiff 的确定性检测器（纯函数，召回优先）。

每个 detect_* 只读 FileDiff，不碰文件系统；每条结果都带 file:line。
精确性由后续 verifier / LLM 收口，这里宁可多报，但不编造。

v1 的已知限制（刻意保留，不在这里解决）：
- 符号只识别 Python 顶层 def/class，缩进的方法不识别；
- 配置键只做行级正则，不解析完整文件（函数内局部变量可能误报）；
- 依赖只认 requirements / pyproject / package.json 的常见写法。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Iterable, Iterator

from app.review.paths import is_test_path
from app.review.types import (
    ConfigKeyChange,
    DependencyChange,
    FileDiff,
    HunkLine,
    MigrationChange,
    SymbolChange,
    TestTouch,
)

# ---------------------------------------------------------------------------
# 通用：把一行的文本解析成 (key, value)，解析器由文件类型决定
# ---------------------------------------------------------------------------
_Parser = Callable[[str], "tuple[str, str] | None"]


def _pair_changes(
    lines: Iterable[HunkLine], parse: _Parser
) -> Iterator[tuple[str, str | None, int | None, str | None, int | None]]:
    """在一个 hunk 内按 key 配对删除行和新增行。

    产出 (key, old_value, old_line, new_value, new_line)。
    只新增 / 只删除时，对应一侧为 None。
    """
    pending: dict[str, tuple[str, int | None]] = {}
    for ln in lines:
        if ln.kind == "context":
            continue
        parsed = parse(ln.text)
        if parsed is None:
            continue
        key, value = parsed
        if ln.kind == "del":
            pending[key] = (value, ln.old_line)
        else:  # add：有同 key 的删除行就配对成一次修改
            old_value, old_line = pending.pop(key, (None, None))
            yield key, old_value, old_line, value, ln.new_line
    for key, (value, line) in pending.items():
        yield key, value, line, None, None


# ---------------------------------------------------------------------------
# 符号：只认 Python 顶层 def / class
# ---------------------------------------------------------------------------
_PY_DEF_RE = re.compile(r"^(?:async\s+)?def\s+(\w+)\s*\(")
_PY_CLASS_RE = re.compile(r"^class\s+(\w+)")


def detect_symbols(files: Iterable[FileDiff]) -> list[SymbolChange]:
    out: list[SymbolChange] = []
    for f in files:
        for hunk in f.hunks:
            for ln in hunk.lines:
                if ln.kind not in ("add", "del"):
                    continue
                m = _PY_DEF_RE.match(ln.text)
                kind = "function"
                if m is None:
                    m = _PY_CLASS_RE.match(ln.text)
                    kind = "class"
                if m is None:
                    continue
                is_add = ln.kind == "add"
                out.append(SymbolChange(
                    file=f.changed.path,
                    name=m.group(1),
                    kind=kind,
                    line=ln.new_line if is_add else ln.old_line,
                    change="added" if is_add else "removed",
                ))
    return out


# ---------------------------------------------------------------------------
# 配置键：按文件类型分派解析器
# ---------------------------------------------------------------------------
_ENV_RE = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
# config.py / settings.py：只认缩进的类属性，不认模块级大写常量
_PY_SETTING_RE = re.compile(r"^\s+([a-z_][a-z0-9_]*)\s*(?::\s*[^=]+)?=\s*(.*)$")
_YAML_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]+):\s*(.*)$")
_TOML_RE = re.compile(r"^([A-Za-z0-9_.\-]+)\s*=\s*(.*)$")


def _config_parser(path: str) -> _Parser | None:
    name = Path(path).name
    suffix = Path(path).suffix.lower()
    if name.startswith(".env"):
        return lambda text: ((m.group(1), m.group(2).strip())
                             if (m := _ENV_RE.match(text)) else None)
    if name in {"config.py", "settings.py"}:
        return lambda text: ((m.group(1), m.group(2).strip())
                             if (m := _PY_SETTING_RE.match(text)) else None)
    if suffix in {".yml", ".yaml"}:
        return lambda text: ((m.group(1), m.group(2).strip())
                             if (m := _YAML_RE.match(text)) else None)
    # pyproject.toml 归依赖检测，不重复报配置键
    if suffix == ".toml" and name != "pyproject.toml":
        return lambda text: ((m.group(1), m.group(2).strip())
                             if (m := _TOML_RE.match(text)) else None)
    return None


def detect_config_keys(files: Iterable[FileDiff]) -> list[ConfigKeyChange]:
    out: list[ConfigKeyChange] = []
    for f in files:
        parse = _config_parser(f.changed.path)
        if parse is None:
            continue
        for hunk in f.hunks:
            for key, old_v, old_line, new_v, new_line in _pair_changes(hunk.lines, parse):
                out.append(ConfigKeyChange(
                    file=f.changed.path,
                    key=key,
                    line=new_line if new_line is not None else old_line,
                    old_value=old_v,
                    new_value=new_v,
                ))
    return out


# ---------------------------------------------------------------------------
# 数据库迁移：支持 alembic / django / 裸 SQL / prisma 四类常见约定
# ---------------------------------------------------------------------------
_MIG_REVISION_RE = re.compile(r"^revision(?::\s*str)?\s*=\s*[\"'](\w+)[\"']")
_MIG_DOWN_RE = re.compile(r"^down_revision(?::\s*[^=]+)?\s*=\s*(.+)$")
_MIG_OP_RE = re.compile(r"^\s*op\.(\w+)\(")  # alembic，缩进在 def upgrade() 里
_DJANGO_OP_RE = re.compile(r"migrations\.(\w+)\(")
_SQL_OP_RE = re.compile(
    r"\b(create table|alter table|drop table|add column|drop column"
    r"|rename column|create index|drop index)\b",
    re.IGNORECASE,
)


def _migration_tool(path: str) -> str | None:
    """按路径识别迁移框架；识别不了返回 None。"""
    parts = Path(path).parts
    name = Path(path).name
    if path.endswith(".py") and "alembic" in parts and "versions" in parts:
        return "alembic"
    if path.endswith(".py") and "migrations" in parts:  # Django
        return "django"
    if path.endswith(".sql") and any(p in {"migration", "migrations"} for p in parts):
        return "sql"  # Flyway / 手写 SQL 等
    if name == "schema.prisma":
        return "prisma"
    return None


def detect_migrations(files: Iterable[FileDiff]) -> list[MigrationChange]:
    out: list[MigrationChange] = []
    for f in files:
        tool = _migration_tool(f.changed.path)
        if tool is None:
            continue
        # 删除的迁移看旧侧，其余看新侧
        side = "del" if f.changed.status == "deleted" else "add"
        revision: str | None = None
        down: str | None = None
        ops: list[str] = []
        for hunk in f.hunks:
            for ln in hunk.lines:
                if ln.kind != side:
                    continue
                if tool == "alembic":
                    if revision is None and (m := _MIG_REVISION_RE.match(ln.text)):
                        revision = m.group(1)
                    if down is None and (m := _MIG_DOWN_RE.match(ln.text)):
                        down = m.group(1).strip().strip("\"'")
                        down = None if down == "None" else down
                    if (m := _MIG_OP_RE.match(ln.text)):
                        ops.append(m.group(1))
                elif tool == "django":
                    ops.extend(m.group(1) for m in _DJANGO_OP_RE.finditer(ln.text))
                elif tool == "sql":
                    ops.extend(
                        m.group(1).lower().replace(" ", "_")
                        for m in _SQL_OP_RE.finditer(ln.text)
                    )
                # prisma 目前只记录文件变化，不做字段级解析
        out.append(MigrationChange(
            file=f.changed.path,
            change=f.changed.status,
            tool=tool,
            revision=revision,
            down_revision=down,
            operations=tuple(sorted(set(ops))),
        ))
    return out


# ---------------------------------------------------------------------------
# 依赖：requirements*.txt / pyproject.toml / package.json
# ---------------------------------------------------------------------------
_REQUIREMENT_RE = re.compile(
    r"^([A-Za-z0-9_.\-]+)(?:\[[^\]]+\])?\s*(==|>=|<=|~=|!=|>|<)?\s*([^\s;#]+)?"
)
_PYPROJECT_DEP_RE = re.compile(
    r"[\"']([A-Za-z0-9_.\-]+)\s*(==|>=|<=|~=|!=|>|<)\s*([^\"']+)[\"']"
)
_PACKAGE_DEP_RE = re.compile(
    r'["\']([@A-Za-z0-9_./\-]+)["\']\s*:\s*["\']([~^]?\d[^"\']*)["\']'
)


def _requirement_parser(text: str) -> tuple[str, str] | None:
    m = _REQUIREMENT_RE.match(text.strip())
    if m is None:
        return None
    spec = f"{m.group(2) or ''}{m.group(3) or ''}"  # 例如 "==2.0"；无版本时为空串
    return m.group(1), spec


def _dependency_parser(path: str) -> _Parser | None:
    name = Path(path).name
    if name.startswith("requirements") and name.endswith(".txt"):
        return _requirement_parser
    if name == "pyproject.toml":
        return lambda text: ((m.group(1), f"{m.group(2)}{m.group(3).strip()}")
                             if (m := _PYPROJECT_DEP_RE.search(text)) else None)
    if name == "package.json":
        return lambda text: ((m.group(1), m.group(2))
                             if (m := _PACKAGE_DEP_RE.search(text)) else None)
    return None


def detect_dependencies(files: Iterable[FileDiff]) -> list[DependencyChange]:
    out: list[DependencyChange] = []
    for f in files:
        parse = _dependency_parser(f.changed.path)
        if parse is None:
            continue
        for hunk in f.hunks:
            for name, old_v, _old_line, new_v, _new_line in _pair_changes(hunk.lines, parse):
                # requirements 里没有版本要求时解析出空串，统一成 None
                out.append(DependencyChange(
                    file=f.changed.path,
                    name=name,
                    old_version=old_v or None,
                    new_version=new_v or None,
                ))
    return out


# ---------------------------------------------------------------------------
# 测试：路径判定 + 新增用例名
# ---------------------------------------------------------------------------
_TEST_NAME_RE = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)\s*\(")


def detect_tests(files: Iterable[FileDiff]) -> list[TestTouch]:
    out: list[TestTouch] = []
    for f in files:
        if not is_test_path(f.changed.path):
            continue
        names: list[str] = []
        for hunk in f.hunks:
            for ln in hunk.lines:
                if ln.kind == "add" and (m := _TEST_NAME_RE.match(ln.text)):
                    names.append(m.group(1))
        out.append(TestTouch(file=f.changed.path, test_names=tuple(names)))
    return out