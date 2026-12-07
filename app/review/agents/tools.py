"""发布风险审查的只读工具，供 diff_analyst 的 agent 循环按需调用。

工具绑定本次审查的 repo/base/head：
- 只读，不写文件、不执行命令；
- 路径限定在仓库根目录内，敏感文件（.env、密钥）由 code_tools 拒绝；
- 错误转成中文文本返回，让模型能看懂并调整参数，而不是让节点崩掉。
"""

from __future__ import annotations

from pathlib import Path

from langchain_core.tools import tool

from app.agents.code_tools import SandboxError, read_file
from app.review.diff.diff_parser import parse_unified_diff
from app.review.diff.git_diff import GitDiffError, read_unified_diff
from app.review.diff.render import render_file_diffs

MAX_TOOL_DIFF_LINES = 400


def _safe_relpath(raw: str) -> str:
    """拒绝绝对路径和 ..；git 侧还会用 -- 分隔，双重保险。"""
    path = Path(raw)
    if not raw.strip() or path.is_absolute() or ".." in path.parts:
        raise ValueError("path 必须是仓库内的相对路径")
    return path.as_posix()


def make_review_tools(repo: Path, base_sha: str, head_sha: str) -> list:
    """构建绑定到本次审查范围的工具列表。"""
    repo = repo.resolve()

    @tool
    def git_diff(paths: list[str], max_lines: int = MAX_TOOL_DIFF_LINES) -> str:
        """查看本次变更中一个或多个文件的 diff，返回带新旧行号的文本。

        paths 是仓库内相对路径列表，例如 ["app/config.py", "app/api.py"]。
        只看这些文件是否真的出现在本次 diff 里；没有改动会明确告诉你。
        """
        if not paths:
            return "错误：paths 不能为空"
        try:
            rels = [_safe_relpath(path) for path in paths]
            text = read_unified_diff(repo, base_sha, head_sha, paths=rels)
        except (ValueError, GitDiffError) as exc:
            return f"错误：{exc}"
        if not text.strip():
            return f"本次变更没有这些文件的改动：{', '.join(rels)}"

        diffs, gaps = parse_unified_diff(text)
        if not diffs:
            return f"无法解析这些文件的 diff：{', '.join(rels)}"
        limit = max(20, min(int(max_lines), MAX_TOOL_DIFF_LINES))
        rendered = render_file_diffs(diffs, max_lines=limit)
        if gaps:
            rendered += "\n" + "\n".join(f"[{g.kind}] {g.detail}" for g in gaps)
        return rendered

    @tool
    def read_repo_file(
        path: str, start_line: int = 1, max_lines: int = 200,
    ) -> str:
        """读取仓库中的文本文件，返回带行号的片段，用于查看改动附近的上下文。

        path 为仓库内相对路径；敏感文件和依赖/缓存目录会被拒绝。
        """
        try:
            return read_file(repo, path, start_line, max_lines)
        except SandboxError as exc:
            return f"错误：{exc}"

    return [git_diff, read_repo_file]