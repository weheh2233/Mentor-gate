"""Phase 0 数据模型测试：不依赖 git、DB、模型。"""

import json

from app.review.types import (
    ChangeFacts,
    ChangedFile,
    ConfigKeyChange,
    FileDiff,
    Gap,
    Hunk,
    HunkLine,
)


def _facts() -> ChangeFacts:
    return ChangeFacts(
        base="a" * 40,
        head="b" * 40,
        # 故意乱序，验证 to_dict 会排序
        files=(
            ChangedFile(path="z.py", status="modified", language="python",
                        additions=3, deletions=1),
            ChangedFile(path="a.py", status="added", language="python",
                        additions=5, deletions=0),
        ),
        config_keys=(
            ConfigKeyChange(file="config.py", key="bb", line=20, new_value="2"),
            ConfigKeyChange(file="config.py", key="aa", line=10, new_value="1"),
        ),
        gaps=(Gap(kind="binary", detail="logo.bin"),),
    )


def test_to_dict_sorts_lists_and_totals():
    data = _facts().to_dict()

    assert [f["path"] for f in data["files"]] == ["a.py", "z.py"]
    assert [c["key"] for c in data["config_keys"]] == ["aa", "bb"]
    assert data["totals"] == {
        "files": 2, "additions": 8, "deletions": 1, "binary_files": 0,
    }
    assert data["schema_version"] == 1


def test_to_dict_is_json_serializable():
    text = json.dumps(_facts().to_dict(), ensure_ascii=False)

    # asdict 会把 tuple 转成 list，且不能残留 Path/datetime 等对象
    assert isinstance(json.loads(text)["files"], list)
    assert "PosixPath" not in text and "WindowsPath" not in text


def test_binary_file_totals_ignore_missing_counts():
    facts = ChangeFacts(
        base="a" * 40,
        head="b" * 40,
        files=(ChangedFile(path="img.png", status="modified", language="other",
                          additions=None, deletions=None, is_binary=True),),
    )

    assert facts.to_dict()["totals"]["binary_files"] == 1
    assert facts.to_dict()["totals"]["additions"] == 0


def test_file_diff_holds_hunk_lines_with_both_line_numbers():
    diff = FileDiff(
        changed=ChangedFile(path="m.py", status="modified", language="python"),
        hunks=(Hunk(
            old_start=1, old_len=1, new_start=1, new_len=2, section="def f():",
            lines=(
                HunkLine(kind="context", text="def f():", old_line=1, new_line=1),
                HunkLine(kind="add", text="    return 1", old_line=None, new_line=2),
            ),
        ),),
    )

    assert diff.hunks[0].lines[1].new_line == 2
    assert diff.hunks[0].lines[1].old_line is None