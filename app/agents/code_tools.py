"""CodeScout 的只读代码工具与沙箱约束。

设计要点：
- 核心函数 list_dir / read_file / search_code 接收显式 root，便于用临时目录单测；
  @tool 包装只负责从 settings 取仓库根目录、把异常转成中文错误回给模型。
- 三道闸：解析后必须仍在仓库根目录内；敏感文件与依赖/缓存目录一律拒绝；
  文件大小、读取行数、搜索结果数、扫描文件数全部有上限。
- 只读：不提供写文件、删文件、执行命令的能力。
- 单轮调用次数上限不在这里实现，Phase 1 用 ToolCallLimitMiddleware 统一控制。
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections import deque
from pathlib import Path

from langchain_core.tools import tool

from app.config import settings

MAX_FILE_BYTES = 200 * 1024
MAX_READ_LINES = 200
MAX_LIST_ENTRIES = 200
MAX_SEARCH_RESULTS = 50
MAX_SCAN_FILES = 5000
MAX_LINE_CHARS = 500
MAX_DEPTH = 3

IGNORED_DIRS = {
    "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".git",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".idea", ".tox",
}
SENSITIVE_NAMES = {"id_rsa", "id_ed25519", "credentials", "secrets", "passwd"}
SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".crt", ".cer", ".keystore"}


class SandboxError(Exception):
    """沙箱拒绝；消息会原样回给模型，便于它自我修正。"""


# ---------------------------------------------------------------------------
# 路径与黑名单校验
# ---------------------------------------------------------------------------
def _is_forbidden(rel: Path) -> bool:
    """rel 是相对仓库根目录的路径；任一段命中依赖目录或文件名敏感即拒绝。"""
    if any(part.lower() in IGNORED_DIRS for part in rel.parts):
        return True
    name = rel.name.lower()
    if name in SENSITIVE_NAMES or name.startswith(".env"):
        return True
    return rel.suffix.lower() in SENSITIVE_SUFFIXES


def _resolve(root: Path, rel: str) -> Path:
    """把用户给的相对路径解析成绝对路径，并确保仍位于 root 内。"""
    candidate = (root / rel).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise SandboxError("路径越界：只能访问代码仓库根目录内的路径") from exc
    return candidate


def _guard(root: Path, path: Path, *, kind: str = "文件") -> Path:
    """对已解析路径做黑名单与存在性校验，返回相对路径。"""
    rel = path.relative_to(root)
    if rel != Path(".") and _is_forbidden(rel):
        raise SandboxError("禁止访问：该路径属于敏感文件或依赖/缓存目录")
    if not path.exists():
        raise SandboxError(f"{kind}不存在：{rel.as_posix()}")
    return rel


# ---------------------------------------------------------------------------
# 核心逻辑（可独立单测）
# ---------------------------------------------------------------------------
def list_dir(root: Path, rel: str = ".", depth: int = 2) -> str:
    root = root.resolve()
    target = _resolve(root, rel)
    rel_path = _guard(root, target, kind="目录")
    if not target.is_dir():
        raise SandboxError(f"不是目录：{rel_path.as_posix()}")

    depth = max(1, min(int(depth), MAX_DEPTH))
    lines = [f"{rel_path.as_posix()}/"]
    count = 0
    queue: deque[tuple[Path, int]] = deque([(target, 0)])
    while queue:
        current, level = queue.popleft()
        if level >= depth:
            continue
        try:
            children = sorted(current.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
        except OSError:
            continue
        for child in children:
            try:
                resolved = child.resolve()
                child_rel = resolved.relative_to(root)
            except (OSError, ValueError):
                continue  # 符号链接指向仓库外，直接跳过
            if _is_forbidden(child_rel):
                continue
            count += 1
            if count > MAX_LIST_ENTRIES:
                lines.append("...（目录项过多，已截断）")
                return "\n".join(lines)
            indent = "  " * (level + 1)
            suffix = "/" if resolved.is_dir() else ""
            lines.append(f"{indent}{child.name}{suffix}")
            if resolved.is_dir():
                queue.append((resolved, level + 1))
    return "\n".join(lines)


def read_file(
    root: Path,
    rel: str,
    start_line: int = 1,
    max_lines: int = MAX_READ_LINES,
) -> str:
    root = root.resolve()
    target = _resolve(root, rel)
    rel_path = _guard(root, target, kind="文件")
    if not target.is_file():
        raise SandboxError(f"不是文件：{rel_path.as_posix()}")

    size = target.stat().st_size
    if size > MAX_FILE_BYTES:
        raise SandboxError(f"文件过大（{size} 字节，上限 {MAX_FILE_BYTES} 字节）")

    if b"\0" in target.read_bytes()[:2048]:
        raise SandboxError("不是文本文件（含二进制内容）")
    try:
        text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise SandboxError("不是 UTF-8 文本文件") from exc

    lines = text.splitlines()
    if not lines:
        return f"{rel_path.as_posix()} 是空文件"

    start_line = max(1, int(start_line))
    max_lines = max(1, min(int(max_lines), MAX_READ_LINES))
    if start_line > len(lines):
        raise SandboxError(f"起始行 {start_line} 超过文件总行数 {len(lines)}")

    end_line = min(len(lines), start_line - 1 + max_lines)
    body = [
        f"{n:>5}\t{lines[n - 1][:MAX_LINE_CHARS]}"
        for n in range(start_line, end_line + 1)
    ]
    header = f"{rel_path.as_posix()} 第 {start_line}-{end_line} 行，共 {len(lines)} 行"
    return header + "\n" + "\n".join(body)


def search_code(
    root: Path,
    pattern: str,
    glob: str = "**/*",
    max_results: int = MAX_SEARCH_RESULTS,
) -> str:
    root = root.resolve()
    if not pattern:
        raise SandboxError("搜索内容不能为空")
    if Path(glob).is_absolute() or ".." in Path(glob).parts:
        raise SandboxError("glob 不允许绝对路径或 ..")

    max_results = max(1, min(int(max_results), MAX_SEARCH_RESULTS))
    try:
        regex = re.compile(pattern)
        note = ""
    except re.error:
        regex = re.compile(re.escape(pattern))
        note = "（正则无效，已按普通文本搜索）"

    matches: list[str] = []
    scanned = 0
    truncated = False
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in IGNORED_DIRS)
        for filename in sorted(filenames):
            if _is_forbidden(Path(filename)):
                continue
            full = Path(dirpath) / filename
            try:
                resolved = full.resolve()
                rel = resolved.relative_to(root)
            except (OSError, ValueError):
                continue
            if not resolved.is_file() or _is_forbidden(rel):
                continue
            if resolved.stat().st_size > MAX_FILE_BYTES:
                continue
            try:
                text = resolved.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue

            scanned += 1
            if scanned > MAX_SCAN_FILES:
                truncated = True
                break
            if not fnmatch.fnmatch(rel.as_posix(), glob):
                continue
            for line_no, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    matches.append(f"{rel.as_posix()}:{line_no}: {line[:MAX_LINE_CHARS].rstrip()}")
                    if len(matches) >= max_results:
                        break
            if len(matches) >= max_results:
                break
        if len(matches) >= max_results or truncated:
            break

    header = f"搜索 {pattern!r}，匹配 {len(matches)} 条（上限 {max_results}）{note}"
    if truncated:
        header += f"；扫描达到 {MAX_SCAN_FILES} 个文件后停止"
    if not matches:
        return header + "\n未找到匹配内容"
    return header + "\n" + "\n".join(matches)


# ---------------------------------------------------------------------------
# @tool 包装：只负责取 root、把 SandboxError 转成模型能读懂的错误文本。
# ---------------------------------------------------------------------------
def _repo_root() -> Path:
    raw = settings.code_repo_root.strip()
    if not raw:
        raise SandboxError("服务端未配置代码仓库根目录（AGENT_CODE_REPO_ROOT）")
    root = Path(raw).resolve()
    if not root.is_dir():
        raise SandboxError(f"配置的代码仓库根目录不存在：{raw}")
    return root


@tool
def code_list_dir(path: str = ".", depth: int = 2) -> str:
    """列出代码仓库的目录结构。path 为相对仓库根目录的路径，depth 最大 3。"""
    try:
        return list_dir(_repo_root(), path, depth)
    except SandboxError as exc:
        return f"错误：{exc}"


@tool
def code_read_file(path: str, start_line: int = 1, max_lines: int = MAX_READ_LINES) -> str:
    """读取仓库中的文本文件，返回带行号的代码片段。path 为相对仓库根目录的路径。"""
    try:
        return read_file(_repo_root(), path, start_line, max_lines)
    except SandboxError as exc:
        return f"错误：{exc}"


@tool
def code_search(pattern: str, glob: str = "**/*", max_results: int = MAX_SEARCH_RESULTS) -> str:
    """在仓库中按正则搜索代码，返回「文件:行号: 内容」。glob 可限定文件类型，如 **/*.py。"""
    try:
        return search_code(_repo_root(), pattern, glob, max_results)
    except SandboxError as exc:
        return f"错误：{exc}"


CODE_TOOLS = [code_list_dir, code_read_file, code_search]