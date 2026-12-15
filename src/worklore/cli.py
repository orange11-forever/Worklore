import argparse
import os
from getpass import getpass
from pathlib import Path
from uuid import UUID

import psycopg
import uvicorn
from dotenv import load_dotenv
from fastapi import HTTPException

from worklore.db import migrate, transaction
from worklore.identity.pilot import seed_pilot


def read_password(label: str) -> str:
    password = getpass(f"{label}的密码（至少 12 个字符） ")
    if not 12 <= len(password) <= 1024:
        raise ValueError("密码长度须在 12 到 1024 个字符之间")
    if password != getpass("再次输入密码 "):
        raise ValueError("两次输入的密码不一致")
    return password


def main() -> None:
    parser = argparse.ArgumentParser(prog="worklore", description="Worklore 智能组织协作平台，支持多组织工作空间、个人委托与项目分享")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="执行 PostgreSQL 数据库迁移")
    commands.add_parser("seed-pilot", help="交互创建试点组织与账号")
    commands.add_parser("runner-build", help="构建 WL-128 检查镜像")
    connector = commands.add_parser("connector", help="只处理已配置项目的有效批准，每次运行一轮")
    target = connector.add_mutually_exclusive_group()
    target.add_argument("--import-base", action="store_true", help="从指定仓库只读导入基准")
    target.add_argument("--import-rework", type=Path, help="载入独立返工试验的已登记缺陷文件")
    target.add_argument("--reconcile", type=UUID, help="按操作编号对账并恢复未执行的动作")
    evidence = commands.add_parser("evidence", help="导出脱敏的试点证据")
    evidence.add_argument("--scenario", type=UUID, required=True, help="已确认的基线 UUID")
    commands.add_parser("preflight", help="只读核对真实试点所需配置")
    worker = commands.add_parser("worker", help="投递交接、领取任务并续租")
    worker.add_argument("--once", action="store_true", help="最多处理一项任务后退出")
    register = commands.add_parser("source-register", help="按本机可信目录登记只读来源")
    register.add_argument("--org", type=UUID, required=True)
    register.add_argument("--project", type=UUID, required=True)
    register.add_argument("--alias", required=True)
    sync = commands.add_parser("source-sync", help="仅同步经批准的项目快照")
    sync.add_argument("--binding", type=UUID, required=True)
    sync.add_argument("--origin", choices=["local", "github"], required=True)
    sync.add_argument("--issue", type=int)
    web = commands.add_parser("web", help="启动本地网页")
    web.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    try:
        if args.command in ("connector", "evidence", "preflight"):
            load_dotenv(Path.cwd() / ".env")
        if args.command == "source-register":
            from worklore.sources.catalog import register as register_source

            with transaction() as tx:
                key = register_source(tx, args.org, args.project, args.alias)
            print("来源编号", key)
        elif args.command == "source-sync":
            from worklore.sources.sync import refresh

            print("快照编号", refresh(args.binding, origin=args.origin, issue=args.issue, transaction=transaction))
        elif args.command == "connector":
            _connect(args)
        elif args.command == "evidence":
            from worklore.pilot.evidence import export

            print(export(args.scenario))
        elif args.command == "preflight":
            from worklore.pilot.preflight import preflight

            blockers = preflight()
            for item in blockers:
                print(f"[{item.code}] {item.reason}")
            if blockers:
                parser.exit(2, "blocked · 真实试点尚未就绪。\n")
            print("只读预检通过，仍需核对正式交付和独立返工证据。")
        elif args.command == "migrate":
            applied = migrate()
            print("已执行 " + "、".join(applied) if applied else "数据库已是最新版本。")
        elif args.command == "runner-build":
            from worklore.verification.runner import build_image

            build_image()
        elif args.command == "worker":
            from worklore.agents.providers import ChatCompletionsModel
            from worklore.worker import run

            run(transaction, ChatCompletionsModel(), once=args.once)
        elif args.command == "seed-pilot":
            lin_password = read_password("林悦（lin）")
            chen_password = read_password("陈舟（chen）")
            if lin_password == chen_password:
                raise ValueError("两个试点账号须使用不同密码")
            with transaction() as tx:
                created = seed_pilot(tx, lin_password, chen_password)
            print("已创建试点组织、账号和项目。" if created else "已有标识为 pilot 的组织，未修改现有数据。")
        else:
            uvicorn.run("worklore.app:create_app", factory=True, host="127.0.0.1", port=args.port)
    except (HTTPException, OSError, psycopg.Error):
        parser.exit(1, "Worklore 操作失败，请检查配置、访问权限和当前审批状态。\n")
    except (ValueError, RuntimeError) as exc:
        if args.command in ("evidence", "preflight"):
            parser.exit(1, "无法核对试点配置或证据，请检查基线、记录和运行环境。\n")
        parser.exit(1, f"Worklore：{exc}\n")


def _connect(args):
    from worklore.delivery.github import GitHub
    from worklore.delivery.reconcile import reconcile
    from worklore.delivery.service import deliver, import_base

    try:
        org = UUID(os.getenv("WORKLORE_CONNECTOR_ORG", ""))
        project = UUID(os.getenv("WORKLORE_CONNECTOR_PROJECT", ""))
    except ValueError:
        raise ValueError("请指定连接器的组织和项目 UUID") from None
    repo = GitHub.from_env(org, project)
    if args.import_base or args.import_rework:
        if args.import_base:
            repo.preflight()
        print("本地基准", import_base(repo, rework=args.import_rework))
        return
    if args.reconcile:
        result = reconcile(args.reconcile, repository=repo)
        print(result.id, result.status)
        return
    with transaction() as tx:
        decisions = tx.execute(
            """SELECT t.output_id FROM tasks t JOIN project_repositories p ON p.project_id=t.project_id
               LEFT JOIN deliveries d ON d.decision_id=t.output_id
               WHERE t.kind='deliver' AND t.state='approved' AND t.org_id=%s AND t.project_id=%s
                 AND p.repository=%s AND (d.id IS NULL OR d.status IN ('pending','pushed'))
               ORDER BY t.created_at""", (org, project, repo.repository),
        ).fetchall()
    if not decisions:
        print("当前项目没有待执行的批准。")
    for row in decisions:
        try:
            result = deliver(row["output_id"], transaction=transaction, repository=repo)
        except HTTPException as exc:
            if exc.status_code not in (403, 404, 409):
                raise
            print(row["output_id"], "审批已失效，请重新核对")
            continue
        print(result.id, result.status)
