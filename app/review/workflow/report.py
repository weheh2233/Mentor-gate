"""report_writer 节点：把 state 组装成 Markdown + JSON。

确定性模板：不调模型、不新增事实，只使用 change_facts / checks_to_run /
change_summary 里已有的内容。风险项、引用列表在 Phase 2/3 接入。
"""

from __future__ import annotations

from typing import Any

from app.review.workflow.state import ReviewState


def _short(value: str | None) -> str:
    return (value or "")[:8]


def _cell(value: Any) -> str:
    """表格单元格：压成一行并转义竖线。"""
    return " ".join(str(value).split()).replace("|", "\\|")


def _value(value: Any) -> str:
    """None 表示这一侧不存在（纯新增/纯删除）。"""
    return "∅" if value is None else str(value)


def _count(value: Any) -> str:
    return "?" if value is None else str(value)


def _file_table(files: list[dict]) -> list[str]:
    lines = [
        "| 文件 | 状态 | 语言 | 增/删 | 备注 |",
        "|---|---|---|---|---|",
    ]
    for f in files:
        notes = []
        if f.get("is_binary"):
            notes.append("binary")
        if f.get("is_lockfile"):
            notes.append("lockfile")
        if f.get("old_path"):
            notes.append(f"原名 {f['old_path']}")
        lines.append(
            f"| `{_cell(f['path'])}` | {f.get('status')} | "
            f"{f.get('language', 'other')} | "
            f"+{_count(f.get('additions'))}/-{_count(f.get('deletions'))} | "
            f"{'；'.join(notes)} |"
        )
    return lines


_KIND_LABELS = {
    "config": "配置",
    "api": "公共 API",
    "migration": "数据库迁移",
    "test": "测试",
    "dependency": "依赖",
}
_STATUS_LABELS = {"pass": "通过", "fail": "未通过", "unknown": "待核实"}
_SCOPE_LABELS = {"global": "团队", "private": "项目"}


def _checks_table(checks: list[dict]) -> list[str]:
    lines = [
        "| 检查项 | 状态 | 说明 | 证据 |",
        "|---|---|---|---|",
    ]
    for c in checks:
        kind = _KIND_LABELS.get(c.get("kind"), c.get("kind") or "?")
        status = _STATUS_LABELS.get(c.get("status"), c.get("status") or "?")
        evidence = "、".join(
            f"`{_cell(e)}`" for e in (c.get("evidence") or [])
        ) or "—"
        lines.append(
            f"| {kind} | {status} | {_cell(c.get('detail') or '')} | {evidence} |"
        )
    return lines


def _subsection(lines: list[str], title: str, items: list[str]) -> None:
    if items:
        lines.extend(["", f"### {title}", ""])
        lines.extend(f"- {item}" for item in items)


def _symbol_line(s: dict) -> str:
    where = f"{s['file']}:{s['line']}" if s.get("line") is not None else s["file"]
    action = "新增" if s["change"] == "added" else "删除"
    kind = "函数" if s["kind"] == "function" else "类"
    return f"`{where}` {action}{kind} `{s['name']}`"


def _config_line(c: dict) -> str:
    where = f"{c['file']}:{c['line']}" if c.get("line") is not None else c["file"]
    return f"`{where}` `{c['key']}`: {_value(c.get('old_value'))} → {_value(c.get('new_value'))}"


def _migration_line(m: dict) -> str:
    ops = "、".join(m.get("operations") or []) or "无"
    return (
        f"`{m['file']}` ({m['change']}, tool={m.get('tool', 'unknown')}) "
        f"revision={m.get('revision') or '未知'} "
        f"down={m.get('down_revision') or '无'} ops={ops}"
    )


def _dependency_line(d: dict) -> str:
    return (
        f"`{d['file']}` `{d['name']}`: "
        f"{_value(d.get('old_version'))} → {_value(d.get('new_version'))}"
    )


def _test_line(t: dict) -> str:
    names = "、".join(t.get("test_names") or []) or "（未识别到新增用例）"
    return f"`{t['file']}` 新增用例：{names}"


def _score(value: Any) -> str:
    return f"{value:.3f}" if isinstance(value, (int, float)) else "—"


def _doc_evidence_lines(
    findings: list[dict], missing: list[str], status: str,
) -> list[str]:
    if status == "failed":
        return ["> 文档检索不可用，本次未做文档一致性校验。"]

    lines: list[str] = []
    if findings:
        lines.extend([
            "| 实体 | 文档 | 范围 | 位置 | 分数 | 摘要 |",
            "|---|---|---|---|---|---|",
        ])
        for card in findings:
            heading = " > ".join(card.get("heading_path") or [])
            page = card.get("page")
            loc = heading or "—"
            if page is not None:
                loc += f"（p.{page}）"
            snippet = _cell((card.get("content") or "")[:160])
            scope = _SCOPE_LABELS.get(card.get("scope"), "未知")
            lines.append(
                f"| `{card.get('entity') or '—'}` | "
                f"{_cell(card.get('title') or '—')} | {scope} | "
                f"{_cell(loc)} | {_score(card.get('score'))} | {snippet} |"
            )

    if missing:
        lines.extend(["", "文档未覆盖的实体："])
        lines.extend(f"- `{entity}`" for entity in missing)

    if not lines:
        lines.append("- 无（文档库为空或未命中）")
    return lines


def _timeline_lines(timeline: list[dict]) -> list[str]:
    """把节点轨迹压成简短列表；工具轨迹缩进在 agent 节点下面。"""
    lines: list[str] = []
    for entry in timeline:
        node = entry.get("node") or entry.get("agent") or "?"
        details = []
        if entry.get("checks"):
            details.append("检查项 " + "、".join(entry["checks"]))
        if entry.get("status"):
            details.append(f"状态 {entry['status']}")
        if entry.get("tool_calls") is not None:
            details.append(f"工具调用 {entry['tool_calls']} 次")
        if entry.get("mode"):
            details.append(f"模式 {entry['mode']}")
        if entry.get("queries") is not None:
            details.append(f"检索 {len(entry['queries'])} 次")
        if entry.get("findings") is not None:
            details.append(f"证据 {entry['findings']} 条")
        if entry.get("missing") is not None:
            details.append(f"未覆盖 {entry['missing']} 个")
        if entry.get("degraded") is not None:
            details.append("降级" if entry["degraded"] else "正常")
        lines.append(f"- `{node}`" + (f"：{'；'.join(details)}" if details else ""))
        for call in entry.get("tool_trace") or []:
            args = ", ".join(
                f"{k}={v}" for k, v in (call.get("args") or {}).items()
            )
            lines.append(f"  - `{call.get('name')}({args})`")
    return lines


def report_writer(state: ReviewState) -> dict[str, Any]:
    facts = state.get("change_facts") or {}
    summary = state.get("change_summary") or {}
    checks_to_run = list(state.get("checks_to_run") or [])
    check_results = list(state.get("checks") or [])
    doc_findings = list(state.get("doc_findings") or [])
    doc_missing = list(state.get("doc_missing") or [])
    doc_status = state.get("doc_status") or ""
    status = summary.get("status")
    files = facts.get("files") or []
    gaps = facts.get("gaps") or []

    lines = [
        "# 发布风险审查报告",
        "",
        f"- 仓库：`{state.get('repo_path') or '（未提供）'}`",
        f"- 比较范围：`{_short(facts.get('base'))}..{_short(facts.get('head'))}`",
    ]
    if facts.get("merge_base"):
        lines.append(f"- 比较基准（merge-base）：`{_short(facts['merge_base'])}`")

    # 1. 变更摘要
    lines.extend(["", "## 1. 变更摘要", ""])
    if status == "failed":
        lines.append("> 模型分析不可用，以下为规则摘要。")
        lines.append("")
    lines.append(summary.get("summary") or "（无摘要）")

    highlights = summary.get("highlights") or []
    lines.extend(["", "**值得关注的变更点**", ""])
    if highlights:
        for h in highlights:
            loc = f"`{h['file']}:{h['line']}`" if h.get("line") else f"`{h['file']}`"
            lines.append(f"- {loc} {h['note']}")
    else:
        lines.append("- 无")

    # 2. 检查结果
    lines.extend(["", "## 2. 检查结果", ""])
    if check_results:
        lines.extend(_checks_table(check_results))
        if any(c.get("status") == "fail" for c in check_results):
            lines.extend(["", "> 存在未通过的检查项，发布前需人工确认。"])
        if any(c.get("status") == "unknown" for c in check_results):
            lines.extend(["", "> 有检查项待核实，需结合文档或人工确认。"])
    else:
        lines.append("- 无（本次变更未触发确定性检查）")

    # 3. 文档证据
    lines.extend(["", "## 3. 文档证据", ""])
    lines.extend(_doc_evidence_lines(doc_findings, doc_missing, doc_status))

    # 4. 变更事实
    lines.extend(["", "## 4. 变更事实", "", "### 文件", ""])
    lines.extend(_file_table(files) if files else ["- 无"])
    _subsection(lines, "符号", [_symbol_line(s) for s in facts.get("symbols") or []])
    _subsection(lines, "配置键", [_config_line(c) for c in facts.get("config_keys") or []])
    _subsection(lines, "数据库迁移", [
        _migration_line(m) for m in facts.get("migrations") or []
    ])
    _subsection(lines, "依赖", [
        _dependency_line(d) for d in facts.get("dependencies") or []
    ])
    _subsection(lines, "测试", [
        _test_line(t) for t in facts.get("tests_touched") or []
    ])

    # 5. 风险项占位
    lines.extend([
        "", "## 5. 风险项", "",
        "> Phase 2/3 接入文档一致性检查与 verifier 后填充；当前版本不判断风险。",
    ])

    # 6. 未覆盖项
    uncovered: list[str] = [f"{g['kind']}: {g['detail']}" for g in gaps]
    if status == "failed":
        uncovered.append(f"模型变更分析不可用：{summary.get('error') or '未知原因'}")
    if facts.get("migrations"):
        uncovered.append("迁移是否已执行无法从 git 核实，需人工确认。")
    if doc_status == "failed":
        uncovered.append("文档检索不可用，本次未做文档一致性校验。")
    lines.extend(["", "## 6. 未覆盖项", ""])
    lines.extend(f"- {item}" for item in uncovered)
    if not uncovered:
        lines.append("- 无")

    # 7. 引用占位
    lines.extend([
        "", "## 7. 引用", "",
        "> verifier 接入后由证据卡生成。",
    ])

    # 8. 执行轨迹（含 agent 的工具调用）
    degraded = status == "failed" or bool(gaps)
    # 节点自己的 timeline 条目要等返回后才合并，这里手动补上，让报告自包含
    timeline = [
        *(state.get("timeline") or []),
        {"node": "report_writer", "degraded": degraded},
    ]
    trace_lines = _timeline_lines(timeline)
    lines.extend(["", "## 8. 执行轨迹", ""])
    lines.extend(trace_lines if trace_lines else ["- 无"])

    report_json = {
        "schema_version": 1,
        "repo_path": state.get("repo_path"),
        "base": facts.get("base"),
        "head": facts.get("head"),
        "merge_base": facts.get("merge_base"),
        "totals": facts.get("totals") or {},
        "checks_to_run": checks_to_run,
        "checks": check_results,
        "doc_findings": doc_findings,
        "doc_missing": doc_missing,
        "doc_status": doc_status,
        "change_summary": summary,
        "change_facts": facts,
        "gaps": gaps,
        "timeline": timeline,
        "degraded": degraded,
    }
    return {
        "report_md": "\n".join(lines) + "\n",
        "report_json": report_json,
        "timeline": [{
            "node": "report_writer",
            "degraded": report_json["degraded"],
        }],
    }