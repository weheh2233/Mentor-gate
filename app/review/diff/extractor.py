"""Phase 0 唯一对外入口：仓库 + base/head -> ChangeFacts。

流程：校验仓库 -> 解析 SHA -> 取 diff -> 解析 -> 检测器。
不调模型、不连数据库；任何一步失败抛 GitDiffError。
"""

from __future__ import annotations

from pathlib import Path

from app.review.diff.detectors import (
    detect_config_keys,
    detect_dependencies,
    detect_migrations,
    detect_symbols,
    detect_tests,
)
from app.review.diff.diff_parser import parse_unified_diff
from app.review.diff.git_diff import (
    MAX_DIFF_CHARS,
    ensure_repo_allowed,
    read_unified_diff,
    resolve_commit,
    resolve_merge_base,
)
from app.review.types import ChangeFacts, Gap


def extract_change_facts(
    repo: Path | str,
    base: str,
    head: str,
    *,
    merge_base: bool = True,
    timeout: float = 30.0,
) -> ChangeFacts:
    root = ensure_repo_allowed(Path(repo))
    base_sha = resolve_commit(root, base, timeout=timeout)
    head_sha = resolve_commit(root, head, timeout=timeout)

    # merge_base=True 时按 PR 语义比较共同祖先与 head
    mb = resolve_merge_base(root, base_sha, head_sha, timeout=timeout) \
        if merge_base else None
    text = read_unified_diff(root, mb or base_sha, head_sha, timeout=timeout)

    gaps: list[Gap] = []
    if len(text) > MAX_DIFF_CHARS:
        text = text[:MAX_DIFF_CHARS]
        gaps.append(Gap("truncated", f"diff 超过 {MAX_DIFF_CHARS} 字符，已截断"))

    diffs, parse_gaps = parse_unified_diff(text)
    return ChangeFacts(
        base=base_sha,
        head=head_sha,
        merge_base=mb,
        # 只保留文件级摘要；hunk 明细由检测器消费，不进 ChangeFacts
        files=tuple(d.changed for d in diffs),
        symbols=tuple(detect_symbols(diffs)),
        config_keys=tuple(detect_config_keys(diffs)),
        migrations=tuple(detect_migrations(diffs)),
        dependencies=tuple(detect_dependencies(diffs)),
        tests_touched=tuple(detect_tests(diffs)),
        gaps=tuple([*gaps, *parse_gaps]),
    )