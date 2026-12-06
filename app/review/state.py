"""发布风险审查图的共享状态（Phase 1 最小版）。

约定：
- total=False：所有字段可选，节点只返回自己写的增量，不做全量赋值；
- change_facts 存 ChangeFacts.to_dict()，因为图节点之间传普通 dict 最省事，
  也方便直接落盘到 data/reviews/{job_id}/change_facts.json；
- timeline 用 operator.add 追加，记录每个节点的轨迹；
- Phase 2/3 的 doc_findings / verification / citations 等到对应阶段再加，
  不提前定义空壳。
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class ReviewState(TypedDict, total=False):
    # --- 入口写入 ---
    repo_path: str
    base: str
    head: str

    # --- Phase 0 提取器产出（ChangeFacts.to_dict()）---
    change_facts: dict[str, Any]

    # --- scope 产出：本次要跑的确定性检查项 ---
    checks_to_run: list[str]

    # --- deterministic_checks 产出：每条检查的结构化结果 ---
    checks: list[dict]

    # --- diff_analyst 产出（Phase 1：变更摘要）---
    change_summary: dict[str, Any]

    # --- doc_researcher 产出 ---
    doc_findings: list[dict]   # EvidenceCard 转成的 dict
    doc_missing: list[str]     # agent 明确判定“文档未覆盖”的实体
    doc_status: str            # ok / empty / failed

    # --- report_writer 产出 ---
    report_md: str
    report_json: dict[str, Any]

    # --- 节点轨迹，按追加合并 ---
    timeline: Annotated[list[dict[str, Any]], operator.add]