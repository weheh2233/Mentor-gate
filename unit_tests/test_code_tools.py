"""CodeScout 只读沙箱单测：用临时目录造仓库，不碰真实项目。"""

import pytest

from app.agents import code_tools


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "api.py").write_text(
        "import os\n\ndef chat_stream():\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "app" / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / "app" / "__pycache__").mkdir()
    (tmp_path / "app" / "__pycache__" / "x.py").write_text("bad\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "pkg.js").write_text("bad\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# demo\n", encoding="utf-8")
    (tmp_path / "binary.bin").write_bytes(b"\x00\x01\x02")
    return tmp_path.resolve()


def test_list_dir_lists_visible_entries_and_skips_forbidden(repo):
    out = code_tools.list_dir(repo, ".", 2)
    assert "app/" in out
    assert "api.py" in out
    assert "README.md" in out
    assert "__pycache__" not in out
    assert "node_modules" not in out
    assert ".env" not in out


def test_list_dir_rejects_traversal(repo):
    with pytest.raises(code_tools.SandboxError, match="路径越界"):
        code_tools.list_dir(repo, "../", 1)


def test_read_file_returns_numbered_range(repo):
    out = code_tools.read_file(repo, "app/api.py", start_line=1, max_lines=2)
    assert "1\timport os" in out
    assert "2\t" in out
    assert "def chat_stream" not in out  # 第 3 行被 max_lines 截掉
    assert "共 4 行" in out


def test_read_file_rejects_sensitive_file(repo):
    with pytest.raises(code_tools.SandboxError, match="禁止访问"):
        code_tools.read_file(repo, "app/.env")


def test_read_file_rejects_binary(repo):
    with pytest.raises(code_tools.SandboxError, match="二进制"):
        code_tools.read_file(repo, "binary.bin")


def test_read_file_rejects_too_large(repo, monkeypatch):
    monkeypatch.setattr(code_tools, "MAX_FILE_BYTES", 5)
    with pytest.raises(code_tools.SandboxError, match="文件过大"):
        code_tools.read_file(repo, "README.md")


def test_read_file_rejects_absolute_path_outside_root(repo):
    outside = repo.parent / "outside.txt"
    with pytest.raises(code_tools.SandboxError, match="路径越界"):
        code_tools.read_file(repo, str(outside))


def test_search_returns_path_line_content(repo):
    out = code_tools.search_code(repo, "chat_stream", "**/*", 50)
    assert "app/api.py:3:" in out
    assert "def chat_stream" in out


def test_search_skips_forbidden_paths(repo):
    out = code_tools.search_code(repo, "SECRET|bad", "**/*", 50)
    assert ".env" not in out
    assert "node_modules" not in out
    assert "__pycache__" not in out
    assert "未找到匹配内容" in out


def test_search_respects_glob(repo):
    out = code_tools.search_code(repo, "# demo", "*.md")
    assert "README.md:1:" in out
    assert "app/api.py" not in out


def test_search_invalid_regex_falls_back_to_literal(repo):
    out = code_tools.search_code(repo, "(", "**/*")
    assert "正则无效" in out
    assert "app/api.py:3:" in out


def test_search_rejects_escaping_glob(repo):
    with pytest.raises(code_tools.SandboxError, match="glob"):
        code_tools.search_code(repo, "x", "../**/*")


def test_tool_wrapper_reports_missing_root(monkeypatch):
    monkeypatch.setattr(code_tools.settings, "code_repo_root", "")
    out = code_tools.code_list_dir.invoke({})
    assert "未配置代码仓库根目录" in out


def test_tool_wrapper_uses_configured_root(repo, monkeypatch):
    monkeypatch.setattr(code_tools.settings, "code_repo_root", str(repo))
    out = code_tools.code_read_file.invoke(
        {"path": "app/api.py", "start_line": 1, "max_lines": 1}
    )
    assert "import os" in out