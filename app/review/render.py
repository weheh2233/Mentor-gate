"""把 ChangeFacts 渲染成给模型看的文本视图（纯函数）。

输入是 ChangeFacts.to_dict() 的结果；输出分区、顺序、格式全部固定：
- 同一个 facts 永远渲染出同一段文本，方便测试和对比；
- 空分区直接省略，不浪费 token；
- 每区最多展示 ITEM_LIMIT 条，总长最多 max_chars，超出明确标注。

模型以后只能基于这份视图（以及工具读到的原文）归纳，不能自己编行号。
"""

from __future__ import annotations

from typing import Any, Callable

from app.review.types import FileDiff

ITEM_LIMIT = 40
MAX_CHARS = 8000


def _fmt_value(value: Any) -> str:
    """None 表示这一侧不存在（纯新增/纯删除）。"""
    return "∅" if value is None else str(value)


def _fmt_count(value: Any) -> str:
    """二进制文件没有行数，用 ? 表示未知。"""
    return "?" if value is None else str(value)


def _add_items(
    lines: list[str], items: list[dict], fmt: Callable[[dict], str],
) -> None:
    for item in items[:ITEM_LIMIT]:
        lines.append(f"- {fmt(item)}")
    if len(items) > ITEM_LIMIT:
        lines.append(f"- …还有 {len(items) - ITEM_LIMIT} 项未展示")


def _format_file(f: dict) -> str:
    flags = []
    if f.get("is_binary"):
        flags.append("binary")
    if f.get("is_lockfile"):
        flags.append("lockfile")
    if f.get("old_path"):
        flags.append(f"原名 {f['old_path']}")
    tail = f"  [{' / '.join(flags)}]" if flags else ""
    return (
        f"{f['path']}  {f['status']}  {f.get('language', 'other')}  "
        f"+{_fmt_count(f.get('additions'))}/-{_fmt_count(f.get('deletions'))}{tail}"
    )


def _format_symbol(s: dict) -> str:
    action = "新增" if s["change"] == "added" else "删除"
    kind = "函数" if s["kind"] == "function" else "类"
    where = f":{s['line']}" if s.get("line") is not None else ""
    return f"{s['file']}{where}  {action}{kind} {s['name']}"


def _format_config(c: dict) -> str:
    where = f":{c['line']}" if c.get("line") is not None else ""
    return (
        f"{c['file']}{where}  {c['key']}: "
        f"{_fmt_value(c.get('old_value'))} → {_fmt_value(c.get('new_value'))}"
    )


def _format_migration(m: dict) -> str:
    ops = "、".join(m.get("operations") or []) or "无"
    return (
        f"{m['file']}  ({m['change']})  tool={m.get('tool', 'unknown')}  "
        f"revision={m.get('revision') or '未知'}  "
        f"down={m.get('down_revision') or '无'}  ops={ops}"
    )


def _format_dependency(d: dict) -> str:
    return (
        f"{d['file']}  {d['name']}: "
        f"{_fmt_value(d.get('old_version'))} → {_fmt_value(d.get('new_version'))}"
    )


def _format_test(t: dict) -> str:
    names = "、".join(t.get("test_names") or []) or "（未识别到新增用例）"
    return f"{t['file']}  新增用例：{names}"


def _format_gap(g: dict) -> str:
    return f"{g['kind']}: {g['detail']}"


def render_change_facts(data: dict[str, Any], *, max_chars: int = MAX_CHARS) -> str:
    totals = data.get("totals", {})
    lines = [
        f"比较范围：{(data.get('base') or '')[:8]}..{(data.get('head') or '')[:8]}",
        f"汇总：{totals.get('files', 0)} 个文件，"
        f"+{totals.get('additions', 0)}/-{totals.get('deletions', 0)}，"
        f"二进制 {totals.get('binary_files', 0)} 个",
    ]
    if data.get("merge_base"):
        lines.append(f"比较基准（merge-base）：{data['merge_base'][:8]}")

    sections = (
        ("文件", data.get("files"), _format_file),
        ("符号", data.get("symbols"), _format_symbol),
        ("配置键", data.get("config_keys"), _format_config),
        ("数据库迁移", data.get("migrations"), _format_migration),
        ("依赖", data.get("dependencies"), _format_dependency),
        ("测试", data.get("tests_touched"), _format_test),
        ("未覆盖项", data.get("gaps"), _format_gap),
    )
    for title, items, fmt in sections:
        if items:
            lines.extend(["", f"【{title}】"])
            _add_items(lines, items, fmt)

    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars] + "\n…（内容过长，已截断）"
    return text


def render_file_diffs(diffs: list[FileDiff], *, max_lines: int = 400) -> str:
    """把 FileDiff 渲染成带行号的文本，供 agent 工具返回给模型。

    每个内容行只标一个行号：新增/上下文用新行号，删除用旧行号；
    这样模型引用时不会把两侧行号搞混。
    """
    lines: list[str] = []
    for d in diffs:
        c = d.changed
        lines.append(
            f"{c.path}  {c.status}  {c.language}  "
            f"+{_fmt_count(c.additions)}/-{_fmt_count(c.deletions)}"
        )
        for h in d.hunks:
            section = f" {h.section}" if h.section else ""
            lines.append(
                f"@@ 旧 {h.old_start},{h.old_len} -> "
                f"新 {h.new_start},{h.new_len} @@{section}"
            )
            for ln in h.lines:
                if ln.kind == "add":
                    marker, no = "+", ln.new_line
                elif ln.kind == "del":
                    marker, no = "-", ln.old_line
                else:
                    marker, no = " ", ln.new_line
                lines.append(f"{no if no is not None else '?':>5} {marker} {ln.text}")
        lines.append("")

    if len(lines) > max_lines:
        return "\n".join(lines[:max_lines]) + f"\n…（超过 {max_lines} 行，已截断）"
    return "\n".join(lines).rstrip()