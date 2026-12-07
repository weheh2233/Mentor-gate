"""确定性检查（Phase 2，纯函数）。

数据流：
    checks_node(state)                     # 图节点：读 state，写 state
      -> run_checks(facts, checks_to_run)  # 按 scope 给的顺序挑函数
         -> check_<kind>(facts)            # 真正的判断逻辑
      -> state["checks"] = [CheckResult 转成的 dict, ...]

输入的 facts 就是 ChangeFacts.to_dict()，每条检查只读它，
不读仓库文件、不调模型。

状态约定：
- pass：检查不适用，或代码侧证据已满足；
- fail：不需要外部信息就能判定的缺口；
- unknown：需要文档、运行环境或人工确认。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Callable

from app.review.paths import (
    is_api_file,
    is_code_file,
    is_config_file,
    is_dependency_file,
    is_model_file,
    is_test_path,
)
from app.review.workflow.state import ReviewState
from app.review.types import CheckResult


@dataclass(frozen=True)
class DocContext:
    """本轮文档检索的精简视图，供检查函数判断“文档覆盖情况”。"""

    findings: tuple[dict[str, Any], ...] = ()
    missing: tuple[str, ...] = ()
    status: str = ""

    def has_evidence(self, entity: str) -> bool:
        return any(c.get("entity") == entity for c in self.findings)

    def has_private_evidence(self, entity: str) -> bool:
        return any(
            c.get("entity") == entity and c.get("scope") == "private"
            for c in self.findings
        )

    def has_global_evidence(self, entity: str) -> bool:
        return any(
            c.get("entity") == entity and c.get("scope") == "global"
            for c in self.findings
        )

    def is_missing(self, entity: str) -> bool:
        return entity in self.missing


def _doc_note(docs: DocContext, entities: list[str]) -> str:
    """给 detail 追加文档覆盖信息；没有跑文档节点时返回空串。"""
    if not docs.status and not docs.findings and not docs.missing:
        return ""
    if docs.status == "failed":
        return "；文档检索不可用，未能核对"

    covered = [e for e in entities if docs.has_evidence(e)]
    missing = [e for e in entities if docs.is_missing(e)]
    private = [e for e in covered if docs.has_private_evidence(e)]
    global_ev = [e for e in covered if docs.has_global_evidence(e)]
    other = [e for e in covered if e not in private and e not in global_ev]

    parts: list[str] = []
    if missing:
        parts.append(f"文档未覆盖 {len(missing)} 项：{', '.join(missing[:3])}")
    if private:
        parts.append(f"命中项目文档 {len(private)} 项")
    if global_ev:
        parts.append(f"仅命中团队规范 {len(global_ev)} 项")
    if other:
        parts.append(f"找到文档证据 {len(other)} 项（来源未知）")
    if not parts:
        return "；未找到文档证据"
    return "；" + "，".join(parts) + "（需人工确认）"


# ---------------------------------------------------------------------------
# 五条检查：输入 facts dict + 文档上下文，输出 CheckResult
# ---------------------------------------------------------------------------
def check_config(
    facts: dict[str, Any], docs: DocContext = DocContext(),
) -> CheckResult:
    """配置键变化，需要和部署/配置文档核对。"""
    keys = facts.get("config_keys") or []
    if keys:
        # detail 只展示前 5 个，避免报告过长；evidence 保留全部用于追溯
        names = [
            f"{c['file']}:{c['line']} {c['key']}"
            if c.get("line") is not None else f"{c['file']} {c['key']}"
            for c in keys[:5]
        ]
        evidence = tuple(
            f"{c['file']}:{c['line']}"
            for c in keys
            if c.get("line") is not None
        )
        detail = f"配置键变化 {len(keys)} 个：{', '.join(names)}"
        if len(keys) > 5:
            detail += " ..."
        detail += _doc_note(docs, [f"config:{c['key'].lower()}" for c in keys])
        return CheckResult(
            kind="config",
            status="unknown",
            detail=detail,
            evidence=evidence,
        )

    config_files = [
        f["path"]
        for f in facts.get("files") or []
        if is_config_file(f["path"])
    ]
    if config_files:
        return CheckResult(
            kind="config",
            status="unknown",
            detail="配置文件变更但未解析出配置键，需人工核对",
            evidence=tuple(config_files),
        )

    return CheckResult(
        kind="config",
        status="pass",
        detail="未涉及配置变更",
    )


def check_api(
    facts: dict[str, Any], docs: DocContext = DocContext(),
) -> CheckResult:
    """公共路由变更是否伴随测试变更。"""
    api_files = [
        f["path"]
        for f in facts.get("files") or []
        if is_api_file(f["path"])
    ]
    if not api_files:
        return CheckResult(
            kind="api",
            status="pass",
            detail="未涉及路由文件更改",
        )

    if facts.get("tests_touched"):
        return CheckResult(
            kind="api",
            status="pass",
            detail="检测到测试文件变更（覆盖程度需人工确认）",
            evidence=tuple(api_files),
        )

    detail = "公共路由文件变更但测试文件未发生变更"
    missing_docs = [p for p in api_files if docs.is_missing(f"api:{p}")]
    if missing_docs:
        detail += f"；文档未覆盖：{', '.join(missing_docs[:3])}"
    return CheckResult(
        kind="api",
        status="fail",
        detail=detail,
        evidence=tuple(api_files),
    )


def check_migration(
    facts: dict[str, Any], docs: DocContext = DocContext(),
) -> CheckResult:
    """有迁移文件，或模型变了却没找到迁移。"""
    migrations = facts.get("migrations") or []
    model_files = [
        f["path"]
        for f in facts.get("files") or []
        if is_model_file(f["path"])
    ]

    if migrations:
        if docs.status == "ok" and docs.is_missing("migration"):
            return CheckResult(
                kind="migration",
                status="unknown",
                detail=(
                    f"发现 {len(migrations)} 个迁移文件"
                    "；文档未覆盖回滚/部署说明，需人工确认"
                ),
                evidence=tuple(m["file"] for m in migrations),
            )
        return CheckResult(
            kind="migration",
            status="pass",
            detail=f"发现 {len(migrations)} 个迁移文件（是否已执行需人工确认）",
            evidence=tuple(m["file"] for m in migrations),
        )

    if model_files:
        return CheckResult(
            kind="migration",
            status="unknown",
            detail="检测到模型/模式文件变更但未发现迁移文件，需人工确认",
            evidence=tuple(model_files),
        )

    return CheckResult(
        kind="migration",
        status="pass",
        detail="未涉及迁移或模型变更",
    )


def check_tests(
    facts: dict[str, Any], docs: DocContext = DocContext(),
) -> CheckResult:
    """改了代码却没改测试，是明确的代码侧缺口；与文档无关。"""
    touched = facts.get("tests_touched") or []
    if touched:
        return CheckResult(
            kind="test",
            status="pass",
            detail=f"涉及 {len(touched)} 个测试文件",
            evidence=tuple(t["file"] for t in touched),
        )

    code_files = [
        f["path"]
        for f in facts.get("files") or []
        if is_code_file(f["path"])
        and f.get("status") != "deleted"
        and not is_test_path(f["path"])
    ]
    if not code_files:
        return CheckResult(
            kind="test",
            status="pass",
            detail="未涉及需要测试的代码变更",
        )

    return CheckResult(
        kind="test",
        status="fail",
        detail="有非测试代码变更但未修改测试",
        evidence=tuple(code_files),
    )


def check_dependency(
    facts: dict[str, Any], docs: DocContext = DocContext(),
) -> CheckResult:
    """依赖版本变化，兼容性需要人工核对。"""
    dependencies = facts.get("dependencies") or []
    manifest_files = [
        f["path"]
        for f in facts.get("files") or []
        if is_dependency_file(f["path"])
    ]

    if dependencies:
        names = "、".join(d["name"] for d in dependencies[:5])
        detail = f"依赖变化 {len(dependencies)} 项：{names}，需核对兼容性"
        detail += _doc_note(
            docs, [f"dependency:{d['name']}" for d in dependencies],
        )
        return CheckResult(
            kind="dependency",
            status="unknown",
            detail=detail,
            evidence=tuple(dict.fromkeys(d["file"] for d in dependencies)),
        )

    if manifest_files:
        return CheckResult(
            kind="dependency",
            status="unknown",
            detail="依赖清单变更但未解析出版本差异，需人工核对",
            evidence=tuple(manifest_files),
        )

    return CheckResult(
        kind="dependency",
        status="pass",
        detail="未涉及依赖变更",
    )


_CHECKERS: dict[str, Callable[[dict[str, Any]], CheckResult]] = {
    "config": check_config,
    "api": check_api,
    "migration": check_migration,
    "test": check_tests,
    "dependency": check_dependency,
}


def run_checks(
    facts: dict[str, Any],
    kinds: list[str],
    docs: DocContext | None = None,
) -> list[CheckResult]:
    """按 scope 给的顺序执行；不认识的 kind 直接跳过。"""
    context = docs or DocContext()
    return [
        _CHECKERS[kind](facts, context)
        for kind in kinds
        if kind in _CHECKERS
    ]


def _to_dict(result: CheckResult) -> dict[str, Any]:
    data = asdict(result)
    data["evidence"] = list(data["evidence"])  # tuple -> list，落 JSON 更自然
    return data


def checks_node(state: ReviewState) -> dict[str, Any]:
    """图节点：读 change_facts / checks_to_run / 文档证据，写 checks + timeline。"""
    facts = state.get("change_facts") or {}
    kinds = state.get("checks_to_run") or []
    docs = DocContext(
        findings=tuple(state.get("doc_findings") or []),
        missing=tuple(state.get("doc_missing") or []),
        status=state.get("doc_status") or "",
    )
    results = run_checks(facts, kinds, docs)
    return {
        "checks": [_to_dict(r) for r in results],
        "timeline": [{
            "node": "deterministic_checks",
            "results": {r.kind: r.status for r in results},
        }],
    }