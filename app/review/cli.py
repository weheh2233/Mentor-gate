"""发布风险审查 CLI。

用法：
    python -m app.review.cli --repo <path> --base <sha> --head <sha> \
        [--out <dir>] [--no-llm]

只读仓库；输出 report.md / report.json / change_facts.json。
--no-llm 跳过模型，走规则摘要，适合离线演示或无 Key 环境。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from app.database import SessionLocal
from app.review.agents.analyst import default_model
from app.review.workflow.context import ReviewContext
from app.review.diff.extractor import extract_change_facts
from app.review.diff.git_diff import GitDiffError
from app.review.workflow.graph import build_review_graph
from app.review.types import ChangeFacts
from app.services.repo_config import RepoConfigError, resolve_user_repo

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT_ROOT = PROJECT_ROOT / "data" / "reviews"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="生成发布风险审查报告")
    parser.add_argument(
        "--repo",
        help="仓库路径；不传时读取 --user-id 绑定的账号仓库",
    )
    parser.add_argument("--base", required=True, help="比较起点（commit/branch/tag）")
    parser.add_argument("--head", required=True, help="比较终点")
    parser.add_argument("--out", help="输出目录；默认 data/reviews/{job_id}")
    parser.add_argument("--no-llm", action="store_true", help="跳过模型，使用规则摘要")
    parser.add_argument(
        "--user-id", type=int, default=0,
        help="文档检索 ACL 用户 id；0 只检索 global 文档",
    )
    parser.add_argument("--timeout", type=float, default=30.0, help="git 超时秒数")
    return parser


def _job_id(facts: ChangeFacts) -> str:
    # 时间戳只影响目录名，不影响报告内容
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{facts.base[:8]}-{facts.head[:8]}"


def main(
    argv: list[str] | None = None, *, doc_researcher_node=None,
) -> int:
    args = _parser().parse_args(argv)

    if args.repo:
        repo = Path(args.repo).resolve()
    elif args.user_id == 0:
        print(
            "错误：未提供 --repo，且 user_id=0 无法读取账号仓库配置。",
            file=sys.stderr,
        )
        return 1
    else:
        try:
            with SessionLocal() as db:
                repo = resolve_user_repo(db, args.user_id)
        except RepoConfigError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 1
        except Exception as exc:  # 数据库不可用等
            print(f"错误：读取账号仓库配置失败：{exc}", file=sys.stderr)
            return 1

    if args.user_id == 0:
        # 0 只匹配 global 文档；真实审查必须传仓库 owner 账号
        print(
            "提示：user_id=0 只会检索 global 文档；"
            "真实审查请传仓库 owner 账号（一个账号对应一个仓库）。",
            file=sys.stderr,
        )

    try:
        facts = extract_change_facts(
            repo, args.base, args.head, timeout=args.timeout,
        )
    except GitDiffError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    model = None if args.no_llm else default_model()
    result = build_review_graph(
        model, doc_researcher_node=doc_researcher_node,
    ).invoke(
        {
            "repo_path": str(repo),
            "base": facts.base,
            "head": facts.head,
            "change_facts": facts.to_dict(),
        },
        context=ReviewContext(user_id=args.user_id),
    )

    out_dir = Path(args.out) if args.out else DEFAULT_OUT_ROOT / _job_id(facts)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.md").write_text(result["report_md"], encoding="utf-8")
    (out_dir / "report.json").write_text(
        json.dumps(result["report_json"], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (out_dir / "change_facts.json").write_text(
        json.dumps(facts.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"报告已生成：{out_dir.resolve()}")
    print(f"变更摘要：{(result.get('change_summary') or {}).get('summary', '（无）')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())