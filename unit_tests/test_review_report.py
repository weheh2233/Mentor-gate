"""report_writer 测试：只验证模板组装，不依赖模型和 git。"""

import json

from app.review.workflow.report import report_writer


def _facts() -> dict:
    return {
        "base": "a" * 40,
        "head": "b" * 40,
        "merge_base": "c" * 40,
        "files": [{
            "path": "app/config.py", "status": "modified", "language": "python",
            "additions": 1, "deletions": 1, "is_binary": False,
            "is_lockfile": False, "old_path": None,
        }],
        "symbols": [],
        "config_keys": [{
            "file": "app/config.py", "key": "timeout", "line": 11,
            "old_value": "10", "new_value": "20",
        }],
        "migrations": [],
        "dependencies": [],
        "tests_touched": [],
        "gaps": [],
        "totals": {"files": 1, "additions": 1, "deletions": 1, "binary_files": 0},
        "schema_version": 1,
    }


def _checks() -> list[dict]:
    return [
        {
            "kind": "config", "status": "unknown",
            "detail": "配置键变化 1 个：timeout",
            "evidence": ["app/config.py:11"],
        },
        {
            "kind": "test", "status": "fail",
            "detail": "有非测试代码变更但未修改测试",
            "evidence": ["app/config.py"],
        },
    ]


def _doc_findings() -> list[dict]:
    return [{
        "id": "doc-1", "source": "doc", "entity": "config:timeout",
        "query": "配置项 timeout", "document_id": 1, "title": "部署手册",
        "heading_path": ["部署", "回滚"], "page": 12, "page_end": 12,
        "content": "回滚步骤说明", "score": 0.9, "scope": "private",
    }]


def _state(**kw) -> dict:
    state = {
        "repo_path": "D:/repo",
        "change_facts": _facts(),
        "checks_to_run": ["config"],
        "checks": _checks(),
        "doc_findings": _doc_findings(),
        "doc_missing": ["dependency:httpx"],
        "doc_status": "ok",
        "change_summary": {
            "summary": "把超时从 10 调到 20。",
            "highlights": [{"file": "app/config.py", "line": 11, "note": "超时变长"}],
            "status": "ok",
        },
    }
    state.update(kw)
    return state


def test_report_contains_summary_checks_and_file_table():
    out = report_writer(_state())
    md = out["report_md"]

    assert md.startswith("# 发布风险审查报告")
    assert "把超时从 10 调到 20。" in md
    assert "`app/config.py:11` 超时变长" in md
    assert "## 2. 检查结果" in md
    assert "| 配置 | 待核实 |" in md
    assert "| 测试 | 未通过 |" in md
    assert "> 存在未通过的检查项，发布前需人工确认。" in md
    assert "## 3. 文档证据" in md
    assert "`config:timeout`" in md
    assert "部署手册" in md
    assert "| 项目 |" in md
    assert "文档未覆盖的实体" in md
    assert "| `app/config.py` | modified | python | +1/-1 |" in md
    assert "`app/config.py:11` `timeout`: 10 → 20" in md
    assert out["report_json"]["checks_to_run"] == ["config"]
    assert out["report_json"]["checks"][0]["kind"] == "config"
    assert out["report_json"]["doc_status"] == "ok"
    assert out["report_json"]["doc_findings"][0]["entity"] == "config:timeout"
    assert out["report_json"]["degraded"] is False


def test_failed_summary_marks_degraded_and_uncovered():
    summary = {
        "summary": "规则摘要", "highlights": [],
        "status": "failed", "error": "RuntimeError: boom",
    }

    out = report_writer(_state(change_summary=summary))

    assert "> 模型分析不可用" in out["report_md"]
    assert "模型变更分析不可用：RuntimeError: boom" in out["report_md"]
    assert out["report_json"]["degraded"] is True


def test_gaps_and_migration_note_go_to_uncovered_section():
    facts = _facts()
    facts["gaps"] = [{"kind": "truncated", "detail": "diff 过大"}]
    facts["migrations"] = [{
        "file": "alembic/versions/x.py", "change": "added", "tool": "alembic",
        "revision": "abc123", "down_revision": None, "operations": ["add_column"],
    }]

    out = report_writer(_state(change_facts=facts))

    assert "truncated: diff 过大" in out["report_md"]
    assert "迁移是否已执行无法从 git 核实" in out["report_md"]
    assert "tool=alembic" in out["report_md"]
    assert out["report_json"]["degraded"] is True


def test_timeline_and_tool_trace_are_included():
    state = _state(timeline=[
        {"node": "scope", "checks": ["config"]},
        {
            "node": "diff_analyst", "status": "ok", "tool_calls": 1,
            "tool_trace": [{"name": "git_diff", "args": {"path": "app/config.py"}}],
        },
    ])

    out = report_writer(state)

    assert "## 8. 执行轨迹" in out["report_md"]
    assert "- `scope`：检查项 config" in out["report_md"]
    assert "  - `git_diff(path=app/config.py)`" in out["report_md"]
    assert "- `report_writer`：正常" in out["report_md"]
    assert [t["node"] for t in out["report_json"]["timeline"]] == [
        "scope", "diff_analyst", "report_writer",
    ]
    assert out["report_json"]["timeline"][1]["tool_trace"][0]["name"] == "git_diff"


def test_doc_failure_is_visible_in_report():
    out = report_writer(_state(doc_status="failed"))

    assert "> 文档检索不可用，本次未做文档一致性校验。" in out["report_md"]
    assert "文档检索不可用" in out["report_md"]
    assert out["report_json"]["doc_status"] == "failed"


def test_same_state_renders_identical_markdown():
    state = _state()

    first = report_writer(state)["report_md"]
    second = report_writer(state)["report_md"]

    assert first == second
    # JSON 里也不能混入不可序列化的对象
    json.dumps(report_writer(state)["report_json"], ensure_ascii=False)