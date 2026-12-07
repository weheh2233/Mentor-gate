"""渲染器测试：输入手写 dict，输出文本断言，不依赖 git。"""

from app.review.diff.render import ITEM_LIMIT, render_change_facts, render_file_diffs
from app.review.types import ChangedFile, FileDiff, Hunk, HunkLine


def _data(**kw) -> dict:
    base = {
        "base": "a" * 40,
        "head": "b" * 40,
        "merge_base": "c" * 40,
        "files": [],
        "symbols": [],
        "config_keys": [],
        "migrations": [],
        "dependencies": [],
        "tests_touched": [],
        "gaps": [],
        "totals": {"files": 0, "additions": 0, "deletions": 0, "binary_files": 0},
        "schema_version": 1,
    }
    base.update(kw)
    return base


def test_header_and_file_line():
    data = _data(
        files=[{
            "path": "app/x.py", "status": "modified", "language": "python",
            "additions": 8, "deletions": 1, "is_binary": False,
            "is_lockfile": False, "old_path": None,
        }],
        totals={"files": 1, "additions": 8, "deletions": 1, "binary_files": 0},
    )

    text = render_change_facts(data)

    assert "比较范围：aaaaaaaa..bbbbbbbb" in text
    assert "比较基准（merge-base）：cccccccc" in text
    assert "- app/x.py  modified  python  +8/-1" in text


def test_config_new_and_deleted_sides_use_empty_marker():
    data = _data(config_keys=[
        {"file": "app/config.py", "key": "new_key", "line": 12,
         "old_value": None, "new_value": "1"},
        {"file": "app/config.py", "key": "gone", "line": 20,
         "old_value": "9", "new_value": None},
    ])

    text = render_change_facts(data)

    assert "【配置键】" in text
    assert "- app/config.py:12  new_key: ∅ → 1" in text
    assert "- app/config.py:20  gone: 9 → ∅" in text


def test_empty_sections_are_omitted():
    text = render_change_facts(_data())

    assert "【配置键】" not in text
    assert "【符号】" not in text
    assert "【未覆盖项】" not in text


def test_binary_file_marks_unknown_counts_and_flag():
    data = _data(files=[{
        "path": "img.png", "status": "modified", "language": "other",
        "additions": None, "deletions": None, "is_binary": True,
        "is_lockfile": False, "old_path": None,
    }])

    text = render_change_facts(data)

    assert "+?/-?" in text
    assert "[binary]" in text


def test_item_limit_and_char_limit_are_explicit():
    symbols = [
        {"file": "app/x.py", "name": f"f{i}", "kind": "function",
         "line": i, "change": "added"}
        for i in range(ITEM_LIMIT + 5)
    ]
    data = _data(symbols=symbols)

    text = render_change_facts(data, max_chars=200)

    assert text.endswith("…（内容过长，已截断）")
    assert len(text) <= 200 + len("\n…（内容过长，已截断）")


def test_migration_line_includes_tool():
    data = _data(migrations=[{
        "file": "prisma/schema.prisma", "change": "modified", "tool": "prisma",
        "revision": None, "down_revision": None, "operations": [],
    }])

    text = render_change_facts(data)

    assert "tool=prisma" in text
    assert "ops=无" in text


def _diff() -> FileDiff:
    return FileDiff(
        changed=ChangedFile(
            path="app/x.py", status="modified", language="python",
            additions=1, deletions=1,
        ),
        hunks=(Hunk(
            old_start=1, old_len=2, new_start=1, new_len=2, section="def f():",
            lines=(
                HunkLine(kind="context", text="def f():", old_line=1, new_line=1),
                HunkLine(kind="del", text="    return 1", old_line=2, new_line=None),
                HunkLine(kind="add", text="    return 2", old_line=None, new_line=2),
            ),
        ),),
    )


def test_render_file_diffs_numbers_each_side():
    text = render_file_diffs([_diff()], max_lines=100)

    assert "app/x.py  modified  python  +1/-1" in text
    assert "@@ 旧 1,2 -> 新 1,2 @@ def f():" in text
    assert "    1   def f():" in text
    assert "    2 -     return 1" in text
    assert "    2 +     return 2" in text


def test_render_file_diffs_truncates():
    text = render_file_diffs([_diff()], max_lines=2)

    assert text.endswith("…（超过 2 行，已截断）")


def test_item_limit_note_when_section_is_large():
    symbols = [
        {"file": "app/x.py", "name": f"f{i}", "kind": "function",
         "line": i, "change": "added"}
        for i in range(ITEM_LIMIT + 3)
    ]

    text = render_change_facts(_data(symbols=symbols), max_chars=100_000)

    assert f"…还有 3 项未展示" in text