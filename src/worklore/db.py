import os
from collections import defaultdict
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


def _migration_paths() -> list[Path]:
    directory = PACKAGE / "migrations"
    if not directory.is_dir():
        directory = ROOT / "migrations"
    paths = sorted(directory.glob("[0-9][0-9][0-9]_*.sql"))
    if not paths:
        raise RuntimeError("未找到数据库迁移文件")
    return paths


def _stage_login_keys(tx: Tx) -> None:
    """Use the same Unicode normalization as login, under the migration lock."""
    from worklore.identity.accounts import normalize_login

    tx.execute("LOCK TABLE organizations, actors, sessions IN ACCESS EXCLUSIVE MODE")
    groups = defaultdict(list)
    keys = []
    for actor in tx.execute("SELECT id, slug FROM actors WHERE kind = 'human' ORDER BY slug"):
        login = actor["slug"].strip()
        key = normalize_login(login)
        groups[key].append(actor["slug"])
        keys.append((actor["id"], login, key))
    invalid = [names for key, names in groups.items() if not key or len(names) > 1]
    if invalid:
        raise RuntimeError(f"用户名规范化后为空或冲突，请先核对旧身份：{invalid!r}")
    ambiguous = tx.execute(
        """SELECT o.slug FROM organizations o LEFT JOIN actors a
             ON a.org_id = o.id AND a.kind = 'human' AND a.is_admin AND a.enabled
           GROUP BY o.id HAVING count(a.id) <> 1 ORDER BY o.slug"""
    ).fetchall()
    if ambiguous:
        raise RuntimeError(f"以下组织需要恰好一名有效管理员以确定所有者：{[row['slug'] for row in ambiguous]!r}")
    tx.execute(
        """CREATE TEMP TABLE legacy_login_keys (
               actor_id uuid PRIMARY KEY, login text NOT NULL, login_key text NOT NULL UNIQUE,
               account_id uuid NOT NULL DEFAULT gen_random_uuid()
           ) ON COMMIT DROP"""
    )
    with tx.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO legacy_login_keys (actor_id, login, login_key) VALUES (%s, %s, %s)", keys,
        )


def migrate(dsn: str | None = None) -> list[str]:
    paths = _migration_paths()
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
            if path.name == "003_accounts.sql":
                _stage_login_keys(tx)
            tx.execute(sql)
            tx.execute(
                "INSERT INTO schema_migrations (filename, digest) VALUES (%s, %s)",
                (path.name, digest),
            )
            applied.append(path.name)
    return applied
