"""体验脚本：账号绑定仓库 → 用账号仓库跑发布风险审查。

前置：
1. 后端运行中，且后端进程设置了 AGENT_CODE_REPO_PARENT；
2. 账号已存在（默认 review-demo / review-demo-pass-1206）。

示例：
    python scripts/demo_review_flow.py --base 909257e --head ed398e9
    python scripts/demo_review_flow.py --base 909257e --head ed398e9 --with-llm
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

import httpx

# 直接运行脚本时 sys.path[0] 是 scripts/，补上项目根目录才能 import app.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _print_checks(data: dict) -> None:
    labels = {"pass": "通过", "fail": "未通过", "unknown": "待核实"}
    print("\n检查结果：")
    for c in data.get("checks") or []:
        print(f"- {c['kind']}: {labels.get(c['status'], c['status'])} | {c['detail']}")


def _print_docs(data: dict) -> None:
    print(f"\n文档状态：{data.get('doc_status')}")
    findings = data.get("doc_findings") or []
    for c in findings:
        loc = " > ".join(c.get("heading_path") or []) or "—"
        print(f"- {c['entity']} | {c.get('title')} | {loc} | p.{c.get('page')}")
    missing = data.get("doc_missing") or []
    if missing:
        print("文档未覆盖：", "、".join(missing))

    for entry in data.get("timeline") or []:
        if entry.get("node") == "doc_researcher":
            print("\n检索轨迹：")
            for q in entry.get("queries") or []:
                print("-", q)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="体验账号仓库 + 发布风险审查")
    parser.add_argument("--api-base", default="http://127.0.0.1:8000")
    parser.add_argument("--username", default="review-demo")
    parser.add_argument("--password", default="review-demo-pass-1206")
    parser.add_argument(
        "--repo", default=str(Path(__file__).resolve().parents[1]),
        help="要绑定的本地仓库路径",
    )
    parser.add_argument("--base", default="909257e")
    parser.add_argument("--head", default="ed398e9")
    parser.add_argument("--with-llm", action="store_true", help="使用真实模型（默认规则降级）")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    # 本进程跑审查时也要有父目录校验；后端进程需要单独设置同一个变量。
    os.environ.setdefault("AGENT_CODE_REPO_PARENT", str(repo.parent))

    try:
        login = httpx.post(
            f"{args.api_base}/auth/login",
            json={"username": args.username, "password": args.password},
            timeout=10,
        )
        login.raise_for_status()
    except Exception as exc:
        print(f"后端调用失败：{exc}")
        print("请先启动后端（另一个终端）：")
        print(f'  $env:AGENT_CODE_REPO_PARENT="{repo.parent}"')
        print(f"  .\\.venv\\Scripts\\python.exe -m uvicorn app.api:app --port 8000")
        return 1

    auth = login.json()
    token = auth["access_token"]
    user_id = auth["user_id"]
    headers = {"Authorization": f"Bearer {token}"}
    print(f"登录成功：{auth['username']}（user_id={user_id}）")

    before = httpx.get(
        f"{args.api_base}/settings/repo", headers=headers, timeout=10,
    ).json()
    print("当前绑定：", before)

    put = httpx.put(
        f"{args.api_base}/settings/repo",
        headers=headers,
        json={"path": str(repo), "name": repo.name},
        timeout=10,
    )
    if put.status_code != 200:
        print("绑定失败：", put.status_code, put.text)
        print("确认后端设置了 AGENT_CODE_REPO_PARENT，且路径位于该目录下。")
        return 1
    print("绑定结果：", put.json())

    # 不传 --repo，让 CLI 从账号配置读取仓库。
    from app.review.cli import main as review_main

    out_dir = Path(tempfile.mkdtemp(prefix="review-demo-"))
    argv = [
        "--base", args.base, "--head", args.head,
        "--user-id", str(user_id), "--out", str(out_dir),
    ]
    if not args.with_llm:
        argv.append("--no-llm")

    print(f"\n开始审查：{args.base}..{args.head}（账号仓库模式）")
    code = review_main(argv)
    if code != 0:
        return code

    data = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
    _print_checks(data)
    _print_docs(data)
    print(f"\n报告目录：{out_dir}")
    print("打开 report.md 查看完整报告。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())