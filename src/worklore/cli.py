import argparse
from getpass import getpass

import psycopg
import uvicorn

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
    worker = commands.add_parser("worker", help="投递交接、领取任务并续租")
    worker.add_argument("--once", action="store_true", help="最多处理一项任务后退出")
    web = commands.add_parser("web", help="启动本地网页")
    web.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    try:
        if args.command == "migrate":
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
    except (ValueError, RuntimeError, psycopg.Error) as exc:
        parser.exit(1, f"Worklore：{exc}\n")
