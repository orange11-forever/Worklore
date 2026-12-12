import os
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import DictRow, dict_row


Tx = psycopg.Connection[DictRow]
PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parents[1]


def database_url() -> str:
    load_dotenv(Path.cwd() / ".env")
    url = os.getenv("WORKLORE_DATABASE_URL")
    if not url:
        raise RuntimeError("请设置 WORKLORE_DATABASE_URL（见 .env.example）")
    return url


@contextmanager
def transaction(dsn: str | None = None) -> Iterator[Tx]:
    with psycopg.connect(dsn or database_url(), row_factory=dict_row, connect_timeout=5) as tx:
        yield tx


def migrate(dsn: str | None = None) -> list[str]:
    directory = PACKAGE / "migrations"
    if not directory.is_dir():
        directory = ROOT / "migrations"
    paths = sorted(directory.glob("[0-9][0-9][0-9]_*.sql"))
    if not paths:
        raise RuntimeError("未找到数据库迁移文件")
    applied = []
    with transaction(dsn) as tx:
        tx.execute("SELECT pg_advisory_xact_lock(70427031)")
        tx.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                filename text PRIMARY KEY,
                digest text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        recorded = {
            row["filename"]: row["digest"]
            for row in tx.execute("SELECT filename, digest FROM schema_migrations")
        }
        if recorded.keys() - {path.name for path in paths}:
            raise RuntimeError("当前版本缺少数据库中已执行的迁移文件")
        for path in paths:
            sql = path.read_text(encoding="utf-8")
            digest = sha256(sql.encode("utf-8")).hexdigest()
            if path.name in recorded:
                if digest != recorded[path.name]:
                    raise RuntimeError(f"已执行的迁移文件被修改：{path.name}")
                continue
            tx.execute(sql)
            tx.execute(
                "INSERT INTO schema_migrations (filename, digest) VALUES (%s, %s)",
                (path.name, digest),
            )
            applied.append(path.name)
    return applied
