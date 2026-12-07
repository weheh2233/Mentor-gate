"""unified diff 文本解析（纯函数）。

输入 `git diff` 的原始输出，输出 FileDiff 列表和 Gap 列表。
不碰文件系统，测试可以直接喂内联字符串。

关键规则：hunk 内容行按 `@@` 头声明的 old_len / new_len 消费，
不能靠行首的 +/-/空格 判断——hunk 里删除一行内容为 "++ foo" 时，
整行是 "+++ foo"，会和文件头混淆。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from app.review.types import ChangedFile, FileDiff, Gap, Hunk, HunkLine, Status

# @@ -旧起点,旧行数 +新起点,新行数 @@ 上下文；行数省略时按 1 处理
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")
# 二进制文件的唯一路径来源（没有 ---/+++ 行）
_BINARY_RE = re.compile(r"^Binary files (.+?) and (.+) differ$")

# 后缀 -> 语言名，只用于报告展示，不追求完整
LANGUAGES = {
    ".py": "python", ".ts": "typescript", ".tsx": "typescript",
    ".js": "javascript", ".jsx": "javascript", ".md": "markdown",
    ".yml": "yaml", ".yaml": "yaml", ".toml": "toml", ".json": "json",
    ".sql": "sql", ".html": "html", ".css": "css", ".sh": "shell",
}

# 锁文件：仍是变更，但后续分析可以降低优先级
LOCKFILES = {
    "poetry.lock", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "uv.lock", "Pipfile.lock", "Cargo.lock", "go.sum",
}


@dataclass
class _Hunk:
    """解析中的可变 hunk，最后转成 frozen 的 Hunk。"""

    old_start: int
    old_len: int
    new_start: int
    new_len: int
    section: str
    lines: list[HunkLine] = field(default_factory=list)


@dataclass
class _FileBuilder:
    """解析中的可变文件块。"""

    status: Status = "modified"
    old_path: str | None = None
    new_path: str | None = None
    header: str = ""  # "diff --git " 之后的原文，路径兜底用
    is_binary: bool = False
    hunks: list[_Hunk] = field(default_factory=list)
    additions: int = 0
    deletions: int = 0
    kept_lines: int = 0      # 已保存的行数，用于截断
    truncated: bool = False


def _unquote(raw: str) -> str:
    """解码 git 引号路径里的转义；\\ooo 表示 UTF-8 字节。

    例：`"a/\\346\\226\\207.py"` -> `a/文.py`
    """
    out = bytearray()
    body = raw[1:-1]
    i = 0
    while i < len(body):
        ch = body[i]
        if ch != "\\":
            out += ch.encode("utf-8")
            i += 1
        elif body[i + 1] in "01234567":
            out.append(int(body[i + 1:i + 4], 8))
            i += 4
        else:  # \\、\" 等：取转义后的字符本身
            out += body[i + 1].encode("utf-8")
            i += 2
    return out.decode("utf-8", "replace")


def _diff_path(raw: str) -> str | None:
    """把 `--- a/x` 里的 "a/x" 变成仓库相对路径；/dev/null 返回 None。"""
    raw = raw.strip()
    if raw == "/dev/null":
        return None
    if raw.startswith('"') and raw.endswith('"'):
        raw = _unquote(raw)
    if raw[:2] in ("a/", "b/"):
        raw = raw[2:]
    return raw


def _header_paths(header: str) -> tuple[str | None, str | None]:
    """兜底：从 `diff --git a/x b/x` 的 "a/x b/x" 里切两个路径。

    只处理普通路径；含空格且被引号包裹的情况由 ---/+++/Binary 行负责。
    """
    left, sep, right = header.partition(" b/")
    if not sep:
        return None, None
    return _diff_path(left), _diff_path("b/" + right)


def _finish_file(
    b: _FileBuilder, max_lines: int
) -> tuple[FileDiff | None, Gap | None]:
    """把解析中的文件块固化成 FileDiff，并处理截断缺口。"""
    old_path, new_path = b.old_path, b.new_path
    if not (old_path or new_path):
        old_path, new_path = _header_paths(b.header)

    if b.status == "deleted":
        path = old_path
    else:
        # 重命名时 new_path 是目标路径；普通修改两者相同
        path = new_path or old_path
    if not path:
        return None, Gap("ambiguous", "文件块缺少路径，已跳过")

    diff = FileDiff(
        changed=ChangedFile(
            path=path,
            status=b.status,
            language=LANGUAGES.get(Path(path).suffix.lower(), "other"),
            old_path=old_path if b.status == "renamed" else None,
            # 二进制文件无法按行统计
            additions=None if b.is_binary else b.additions,
            deletions=None if b.is_binary else b.deletions,
            is_binary=b.is_binary,
            is_lockfile=Path(path).name in LOCKFILES,
        ),
        hunks=tuple(
            Hunk(h.old_start, h.old_len, h.new_start, h.new_len,
                 h.section, tuple(h.lines))
            for h in b.hunks
        ),
    )
    gap = Gap("truncated", f"{path}: hunk 行数超过 {max_lines}，已截断") \
        if b.truncated else None
    return diff, gap


def parse_unified_diff(
    text: str, *, max_hunk_lines_per_file: int = 3000,
) -> tuple[list[FileDiff], list[Gap]]:
    files: list[FileDiff] = []
    gaps: list[Gap] = []
    cur: _FileBuilder | None = None
    hunk: _Hunk | None = None
    old_no = new_no = 0          # 当前行在旧/新文件中的行号
    old_seen = new_seen = 0      # 当前 hunk 已消费的行数

    def flush() -> None:
        nonlocal cur
        if cur is not None:
            diff, gap = _finish_file(cur, max_hunk_lines_per_file)
            if diff is not None:
                files.append(diff)
            if gap is not None:
                gaps.append(gap)
            cur = None

    for line in text.splitlines():
        # --- 1. 当前 hunk 还没消费完，这行就是内容 ---
        if hunk is not None:
            if line.startswith("\\"):
                continue  # "\ No newline at end of file"，不影响行号
            head = line[:1]
            if head == "+":
                kind, old_line, new_line = "add", None, new_no
                old_inc, new_inc = 0, 1
                cur.additions += 1
            elif head == "-":
                kind, old_line, new_line = "del", old_no, None
                old_inc, new_inc = 1, 0
                cur.deletions += 1
            else:
                kind, old_line, new_line = "context", old_no, new_no
                old_inc, new_inc = 1, 1
            content = line[1:] if head in "+- " else line

            if cur.kept_lines < max_hunk_lines_per_file:
                hunk.lines.append(HunkLine(kind, content, old_line, new_line))
                cur.kept_lines += 1
            else:
                cur.truncated = True  # 行号照常推进，只是不再保存

            old_no += old_inc
            new_no += new_inc
            old_seen += old_inc
            new_seen += new_inc
            if old_seen >= hunk.old_len and new_seen >= hunk.new_len:
                hunk = None
            continue

        # --- 2. 文件头与 hunk 头 ---
        if line.startswith("diff --git "):
            flush()
            cur = _FileBuilder(header=line[len("diff --git "):])
        elif cur is None:
            continue
        elif line.startswith("@@"):
            m = _HUNK_RE.match(line)
            if m is None:
                gaps.append(Gap("ambiguous", f"无法解析 hunk 头：{line[:80]}"))
                continue
            hunk = _Hunk(
                old_start=int(m.group(1)),
                old_len=int(m.group(2) or 1),
                new_start=int(m.group(3)),
                new_len=int(m.group(4) or 1),
                section=m.group(5).strip(),
            )
            cur.hunks.append(hunk)
            old_no, new_no = hunk.old_start, hunk.new_start
            old_seen = new_seen = 0
        elif line.startswith("new file mode"):
            cur.status = "added"
        elif line.startswith("deleted file mode"):
            cur.status = "deleted"
        elif line.startswith("rename from "):
            cur.status = "renamed"
            cur.old_path = _diff_path(line[len("rename from "):])
        elif line.startswith("rename to "):
            cur.status = "renamed"
            cur.new_path = _diff_path(line[len("rename to "):])
        elif line.startswith("--- "):
            cur.old_path = cur.old_path or _diff_path(line[4:])
        elif line.startswith("+++ "):
            new = _diff_path(line[4:])
            if new is None:
                cur.status = "deleted"
            cur.new_path = cur.new_path or new
        elif line.startswith("Binary files "):
            cur.is_binary = True
            m = _BINARY_RE.match(line)
            if m is not None:
                cur.old_path = cur.old_path or _diff_path(m.group(1))
                cur.new_path = cur.new_path or _diff_path(m.group(2))
        elif line.startswith("GIT binary patch"):
            cur.is_binary = True
        # index / old mode / new mode / similarity 等行不需要

    flush()
    return files, gaps