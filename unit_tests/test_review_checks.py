"""检查函数测试。

先给出 check_tests 的完整样板和三组用例；其余四条规则你实现后，
照着同样的结构往下加。
"""

from app.review.workflow.checks import (
    DocContext,
    check_api,
    check_config,
    check_dependency,
    check_migration,
    check_tests,
    checks_node,
    run_checks,
)


def _facts(**kw) -> dict:
    data = {
        "files": [],
        "config_keys": [],
        "migrations": [],
        "dependencies": [],
        "tests_touched": [],
    }
    data.update(kw)
    return data


def _file(path: str, status: str = "modified") -> dict:
    return {"path": path, "status": status, "language": "python"}


def test_check_config_marks_key_changes_unknown():
    result = check_config(_facts(config_keys=[{
        "file": "app/config.py", "key": "timeout", "line": 11,
        "old_value": "10", "new_value": "20",
    }]))

    assert result.kind == "config"
    assert result.status == "unknown"
    assert "timeout" in result.detail
    assert result.evidence == ("app/config.py:11",)


def test_check_config_marks_unparsed_config_file_unknown():
    result = check_config(_facts(files=[_file("settings/base.py")]))

    assert result.status == "unknown"
    assert result.evidence == ("settings/base.py",)


def test_check_config_passes_without_config_changes():
    result = check_config(_facts(files=[_file("app/service.py")]))

    assert result.status == "pass"


def test_check_config_detail_ellipsis_only_when_truncated():
    one = check_config(_facts(config_keys=[{
        "file": "app/config.py", "key": "timeout", "line": 11,
    }]))
    many = check_config(_facts(config_keys=[
        {"file": "app/config.py", "key": f"key_{i}", "line": i + 1}
        for i in range(6)
    ]))

    assert not one.detail.endswith("...")
    assert many.detail.endswith(" ...")


def test_check_config_reports_doc_missing():
    result = check_config(
        _facts(config_keys=[{
            "file": "app/config.py", "key": "timeout", "line": 11,
        }]),
        DocContext(missing=("config:timeout",), status="ok"),
    )

    assert result.status == "unknown"
    assert "文档未覆盖" in result.detail


def test_check_config_distinguishes_global_and_private_evidence():
    facts = _facts(config_keys=[{
        "file": "app/config.py", "key": "timeout", "line": 11,
    }])
    private = DocContext(
        findings=({"entity": "config:timeout", "scope": "private"},),
        status="ok",
    )
    team = DocContext(
        findings=({"entity": "config:timeout", "scope": "global"},),
        status="ok",
    )

    assert "命中项目文档" in check_config(facts, private).detail
    assert "仅命中团队规范" in check_config(facts, team).detail


def test_check_config_reports_doc_evidence():
    result = check_config(
        _facts(config_keys=[{
            "file": "app/config.py", "key": "timeout", "line": 11,
        }]),
        DocContext(findings=({"entity": "config:timeout"},), status="ok"),
    )

    assert "文档证据" in result.detail


def test_check_migration_unknown_when_docs_miss_rollback():
    result = check_migration(
        _facts(migrations=[{
            "file": "alembic/versions/x.py", "change": "added", "tool": "alembic",
        }]),
        DocContext(missing=("migration",), status="ok"),
    )

    assert result.status == "unknown"
    assert "回滚" in result.detail


def test_check_dependency_reports_doc_missing():
    result = check_dependency(
        _facts(dependencies=[{
            "file": "requirements.txt", "name": "httpx",
            "old_version": "==1", "new_version": "==2",
        }]),
        DocContext(missing=("dependency:httpx",), status="ok"),
    )

    assert "文档未覆盖" in result.detail


def test_checks_node_passes_doc_context():
    state = {
        "change_facts": _facts(config_keys=[{
            "file": "app/config.py", "key": "timeout", "line": 11,
        }]),
        "checks_to_run": ["config"],
        "doc_findings": [],
        "doc_missing": ["config:timeout"],
        "doc_status": "ok",
    }

    out = checks_node(state)

    assert "文档未覆盖" in out["checks"][0]["detail"]


def test_check_api_passes_without_router_change():
    result = check_api(_facts(files=[_file("app/service.py")]))

    assert result.status == "pass"


def test_check_api_passes_when_tests_changed():
    result = check_api(_facts(
        files=[_file("app/routers/chat.py")],
        tests_touched=[{"file": "tests/test_chat.py", "test_names": []}],
    ))

    assert result.status == "pass"
    assert result.evidence == ("app/routers/chat.py",)


def test_check_api_fails_when_router_has_no_tests():
    result = check_api(_facts(files=[_file("users/views.py")]))

    assert result.status == "fail"
    assert result.evidence == ("users/views.py",)


def test_check_migration_passes_and_uses_migration_evidence():
    result = check_migration(_facts(migrations=[{
        "file": "alembic/versions/x.py", "change": "added", "tool": "alembic",
    }]))

    assert result.kind == "migration"
    assert result.status == "pass"
    assert result.evidence == ("alembic/versions/x.py",)


def test_check_migration_unknown_when_model_changed_without_migration():
    result = check_migration(_facts(files=[_file("app/models.py")]))

    assert result.status == "unknown"
    assert result.evidence == ("app/models.py",)


def test_check_migration_passes_without_migration_or_model_change():
    result = check_migration(_facts(files=[_file("app/service.py")]))

    assert result.status == "pass"


def test_check_dependency_unknown_on_version_change():
    result = check_dependency(_facts(dependencies=[{
        "file": "requirements.txt", "name": "httpx",
        "old_version": "==0.26.0", "new_version": "==0.27.0",
    }]))

    assert result.kind == "dependency"
    assert result.status == "unknown"
    assert result.evidence == ("requirements.txt",)
    assert "httpx" in result.detail


def test_check_dependency_unknown_when_manifest_changed_unparsed():
    result = check_dependency(_facts(files=[_file("pom.xml")]))

    assert result.status == "unknown"
    assert result.evidence == ("pom.xml",)


def test_check_dependency_passes_without_changes():
    result = check_dependency(_facts(files=[_file("app/service.py")]))

    assert result.status == "pass"


def test_check_tests_passes_when_tests_touched():
    result = check_tests(_facts(
        files=[_file("app/service.py"), _file("unit_tests/test_service.py")],
        tests_touched=[{"file": "unit_tests/test_service.py", "test_names": []}],
    ))

    assert result.status == "pass"
    assert result.evidence == ("unit_tests/test_service.py",)


def test_check_tests_fails_when_code_changed_without_tests():
    result = check_tests(_facts(files=[
        _file("app/service.py"),
        _file("README.md", status="modified"),
    ]))

    assert result.status == "fail"
    assert result.evidence == ("app/service.py",)


def test_check_tests_passes_when_no_code_changed():
    result = check_tests(_facts(files=[_file("README.md")]))

    assert result.status == "pass"


def test_check_tests_counts_js_code_too():
    result = check_tests(_facts(files=[_file("src/user.js")]))

    assert result.status == "fail"
    assert result.evidence == ("src/user.js",)


def test_run_checks_only_runs_requested_kinds():
    # 目前只有 test 实现，先用它验证筛选与顺序
    results = run_checks(_facts(files=[_file("app/service.py")]), ["test"])

    assert [r.kind for r in results] == ["test"]
    assert results[0].status == "fail"


def test_checks_node_serializes_results_and_timeline():
    state = {
        "change_facts": _facts(files=[_file("app/service.py")]),
        "checks_to_run": ["test"],
    }

    out = checks_node(state)

    assert out["checks"] == [{
        "kind": "test",
        "status": "fail",
        "detail": "有非测试代码变更但未修改测试",
        "evidence": ["app/service.py"],
    }]
    assert out["timeline"] == [{
        "node": "deterministic_checks",
        "results": {"test": "fail"},
    }]