"""unified diff 解析器测试：全部喂内联字符串，不依赖 git。"""

from app.review.diff.diff_parser import parse_unified_diff

MODIFIED = """\
diff --git a/app/x.py b/app/x.py
index 1111111..2222222 100644
--- a/app/x.py
+++ b/app/x.py
@@ -1,2 +1,3 @@ def f():
 def f():
-    return 1
+    return 2
+    # note
"""

ADDED = """\
diff --git a/new.py b/new.py
new file mode 100644
index 0000000..1111111
--- /dev/null
+++ b/new.py
@@ -0,0 +1,2 @@
+a = 1
+b = 2
"""

DELETED = """\
diff --git a/old.py b/old.py
deleted file mode 100644
index 1111111..0000000
--- a/old.py
+++ /dev/null
@@ -1,2 +0,0 @@
-a = 1
-b = 2
"""

RENAMED = """\
diff --git a/a.py b/b.py
similarity index 100%
rename from a.py
rename to b.py
"""

BINARY = """\
diff --git a/img.png b/img.png
index 1111111..2222222 100644
Binary files a/img.png and b/img.png differ
"""


def test_empty_diff():
    files, gaps = parse_unified_diff("")
    assert files == []
    assert gaps == []


def test_modified_file_line_numbers():
    files, gaps = parse_unified_diff(MODIFIED)

    assert gaps == []
    f = files[0]
    assert (f.changed.path, f.changed.status, f.changed.language) == (
        "app/x.py", "modified", "python",
    )
    assert (f.changed.additions, f.changed.deletions) == (2, 1)

    h = f.hunks[0]
    assert (h.old_start, h.old_len, h.new_start, h.new_len) == (1, 2, 1, 3)
    assert h.section == "def f():"
    # context 双端 +1；add 只有 new；del 只有 old
    assert [(ln.kind, ln.old_line, ln.new_line) for ln in h.lines] == [
        ("context", 1, 1),
        ("del", 2, None),
        ("add", None, 2),
        ("add", None, 3),
    ]
    assert h.lines[1].text == "    return 1"


def test_added_file():
    files, _ = parse_unified_diff(ADDED)

    f = files[0]
    assert (f.changed.path, f.changed.status) == ("new.py", "added")
    assert (f.changed.additions, f.changed.deletions) == (2, 0)
    assert [ln.new_line for ln in f.hunks[0].lines] == [1, 2]
    assert all(ln.old_line is None for ln in f.hunks[0].lines)


def test_deleted_file():
    files, _ = parse_unified_diff(DELETED)

    f = files[0]
    assert (f.changed.path, f.changed.status) == ("old.py", "deleted")
    assert (f.changed.additions, f.changed.deletions) == (0, 2)
    assert all(ln.new_line is None for ln in f.hunks[0].lines)


def test_renamed_file_without_content_change():
    files, _ = parse_unified_diff(RENAMED)

    f = files[0]
    assert f.changed.status == "renamed"
    assert (f.changed.path, f.changed.old_path) == ("b.py", "a.py")
    assert f.hunks == ()


def test_binary_file_has_no_line_counts():
    files, _ = parse_unified_diff(BINARY)

    f = files[0]
    assert f.changed.is_binary is True
    assert f.changed.additions is None
    assert f.changed.deletions is None
    assert f.changed.language == "other"


def test_quoted_path_with_space():
    text = """\
diff --git "a/foo bar.py" "b/foo bar.py"
--- "a/foo bar.py"
+++ "b/foo bar.py"
@@ -1 +1 @@
-x
+y
"""
    files, _ = parse_unified_diff(text)
    assert files[0].changed.path == "foo bar.py"


def test_octal_escaped_chinese_path():
    # 原始字符串保留 \346 字面量，模拟 core.quotePath=true 时的 git 输出
    text = r"""\
diff --git "a/\346\226\207.py" "b/\346\226\207.py"
--- "a/\346\226\207.py"
+++ "b/\346\226\207.py"
@@ -1 +1 @@
-x
+y
"""
    files, _ = parse_unified_diff(text)
    assert files[0].changed.path == "文.py"


def test_second_hunk_uses_its_own_start_lines():
    text = """\
diff --git a/m.py b/m.py
--- a/m.py
+++ b/m.py
@@ -1,2 +1,2 @@
 a
-b
+B
@@ -10,2 +10,3 @@
 c
+d
 e
"""
    files, _ = parse_unified_diff(text)

    second = files[0].hunks[1]
    assert (second.old_start, second.new_start) == (10, 10)
    assert [(ln.kind, ln.old_line, ln.new_line) for ln in second.lines] == [
        ("context", 10, 10),
        ("add", None, 11),
        ("context", 11, 12),
    ]


def test_two_files_are_flushed_separately():
    text = """\
diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -1 +1 @@
-x
+y
diff --git a/b.py b/b.py
--- a/b.py
+++ b/b.py
@@ -1 +1 @@
-z
+w
"""
    files, _ = parse_unified_diff(text)
    assert [f.changed.path for f in files] == ["a.py", "b.py"]


def test_no_newline_marker_is_ignored():
    text = """\
diff --git a/n.py b/n.py
--- a/n.py
+++ b/n.py
@@ -1 +1 @@
-old
+new
\\ No newline at end of file
"""
    files, _ = parse_unified_diff(text)

    lines = files[0].hunks[0].lines
    assert len(lines) == 2
    assert (lines[0].text, lines[1].text) == ("old", "new")


def test_large_hunk_is_truncated_but_counts_stay_correct():
    text = """\
diff --git a/big.py b/big.py
new file mode 100644
--- /dev/null
+++ b/big.py
@@ -0,0 +1,5 @@
+1
+2
+3
+4
+5
"""
    files, gaps = parse_unified_diff(text, max_hunk_lines_per_file=2)

    assert len(files[0].hunks[0].lines) == 2
    assert files[0].changed.additions == 5  # 计数照常，只是不保存全部行
    assert gaps[0].kind == "truncated"