"""CLI 测试：临时 git 仓库 + --no-llm，不依赖真实 API。"""

import json
import subprocess

import pytest

from app.config import settings
from app.review.cli import main


def _git(repo, *args) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    return result.stdout


def _commit(repo, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "code_repo_root", "")
    monkeypatch.setattr(settings, "code_repo_parent", "")

    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "commit.gpgsign", "false")

    (path / "app").mkdir()
    (path / "app" / "x.py").write_text("a = 1\n", encoding="utf-8")
    (path / "requirements.txt").write_text("httpx==0.26.0\n", encoding="utf-8")
    base = _commit(path, "init")

    (path / "app" / "x.py").write_text("a = 2\n", encoding="utf-8")
    (path / ".env.example").write_text("NEW_KEY=1\n", encoding="utf-8")
    (path / "requirements.txt").write_text("httpx==0.27.0\n", encoding="utf-8")
    head = _commit(path, "change")
    return path, base, head


def _fake_doc_node(state, runtime):
    return {
        "doc_findings": [],
        "doc_missing": [],
        "doc_status": "empty",
        "timeline": [{"node": "doc_researcher", "status": "empty", "mode": "skip"}],
    }


def test_cli_without_llm_writes_three_files(repo, tmp_path):
    path, base, head = repo
    out = tmp_path / "out"

    code = main([
        "--repo", str(path), "--base", base, "--head", head,
        "--out", str(out), "--no-llm",
    ], doc_researcher_node=_fake_doc_node)

    assert code == 0
    assert {p.name for p in out.iterdir()} == {
        "report.md", "report.json", "change_facts.json",
    }
    report = (out / "report.md").read_text(encoding="utf-8")
    assert report.startswith("# 发布风险审查报告")
    assert "> 模型分析不可用" in report

    report_json = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report_json["degraded"] is True
    assert report_json["checks_to_run"] == [
        "config", "api", "migration", "test", "dependency",
    ]
    assert [c["kind"] for c in report_json["checks"]] == [
        "config", "api", "migration", "test", "dependency",
    ]
    assert any(
        c["kind"] == "test" and c["status"] == "fail"
        for c in report_json["checks"]
    )
    assert report_json["doc_status"] == "empty"
    assert report_json["doc_findings"] == []

    facts = json.loads((out / "change_facts.json").read_text(encoding="utf-8"))
    assert [f["path"] for f in facts["files"]] == [
        ".env.example", "app/x.py", "requirements.txt",
    ]


def test_cli_requires_repo_or_user_binding(tmp_path, capsys):
    code = main([
        "--base", "HEAD", "--head", "HEAD",
        "--user-id", "0", "--no-llm", "--out", str(tmp_path / "out"),
    ])

    assert code == 1
    assert "未提供 --repo" in capsys.readouterr().err


def test_cli_returns_error_for_bad_revision(repo, tmp_path, capsys):
    path, base, _head = repo

    code = main([
        "--repo", str(path), "--base", "does-not-exist", "--head", base,
        "--out", str(tmp_path / "out"), "--no-llm",
    ])

    assert code == 1
    assert "错误" in capsys.readouterr().err