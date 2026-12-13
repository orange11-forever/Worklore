"""Exercise the real migration runner against isolated historical schemas."""

from secrets import token_urlsafe
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from worklore import db
from worklore.identity.session import find_session, hash_password, open_session


@pytest.fixture(scope="module")
def credentials():
    password = token_urlsafe(24)
    return password, hash_password(password)


@pytest.fixture
def upgrade(test_dsn, monkeypatch):
    # Avoid touching other fixtures or a developer's public schema, even on failure.
    schema = "upgrade_" + uuid4().hex
    with db.transaction(test_dsn) as tx:
        tx.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    dsn = make_conninfo(test_dsn, options=f"-csearch_path={schema}")
    paths = db._migration_paths()

    def install(through):
        monkeypatch.setattr(db, "_migration_paths", lambda: [p for p in paths if int(p.name[:3]) <= through])
        return db.migrate(dsn)

    try:
        yield dsn, install
    finally:
        with db.transaction(test_dsn) as tx:
            tx.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def legacy_data(tx, digest, *, sharing=False):
    org = tx.execute("INSERT INTO organizations (slug, name) VALUES ('team', '旧组织') RETURNING id").fetchone()["id"]
    owner = tx.execute(
        """INSERT INTO actors (org_id, kind, slug, display_name, password_hash, is_admin, version)
           VALUES (%s, 'human', 'Ｓtraße', '负责人', %s, true, 3) RETURNING id""", (org, digest),
    ).fetchone()["id"]
    tx.execute(
        """INSERT INTO actors (org_id, kind, slug, display_name, password_hash, enabled)
           VALUES (%s, 'human', 'member', '同事', %s, true), (%s, 'human', 'disabled', '停用', %s, false)""",
        (org, digest, org, digest),
    )
    tx.execute(
        """INSERT INTO actors (org_id, kind, slug, display_name, owner_id)
           VALUES (%s, 'personal', 'assistant', '助理', %s)""", (org, owner),
    )
    project = tx.execute(
        "INSERT INTO projects (org_id, slug, name) VALUES (%s, 'product', '项目') RETURNING id", (org,),
    ).fetchone()["id"]
    tx.execute(
        "INSERT INTO project_members (project_id, actor_id, org_id, role) VALUES (%s, %s, %s, 'owner')",
        (project, owner, org),
    )
    tx.execute(
        """INSERT INTO identity_commands
               (org_id, command_id, actor_id, action, target_id, input_digest, result_version,
                authorization_role, authorization_actor_version)
           VALUES (%s, gen_random_uuid(), %s, 'set_project_limit', %s, 'digest', 2, 'organization_admin', 3)""",
        (org, owner, project),
    )
    tx.execute(
        """INSERT INTO sessions (token_hash, actor_id, csrf_token, expires_at)
           VALUES (sha256('legacy'::bytea), %s, 'old', CURRENT_TIMESTAMP + interval '1 hour')""", (owner,),
    )
    if sharing:
        draft = tx.execute(
            """INSERT INTO private_drafts (org_id, owner_id, goal, checks, technical_agreement, private_note)
               VALUES (%s, %s, '目标', '', '', '仅本人') RETURNING id""", (org, owner),
        ).fetchone()["id"]
        tx.execute(
            """INSERT INTO project_shares (org_id, project_id, owner_id, source_draft_id, source_version, fields)
               VALUES (%s, %s, %s, %s, 1, '{"goal":"目标"}')""", (org, project, owner, draft),
        )
    return org, owner


def history(tx, *, sharing):
    return {
        "actors": tx.execute("SELECT id, org_id, slug, owner_id, version, enabled FROM actors ORDER BY id").fetchall(),
        "project": tx.execute("SELECT project_id, actor_id, org_id, role FROM project_members").fetchall(),
        "audit": tx.execute(
            """SELECT command_id, actor_id, authorization_role, authorization_actor_version, applied_at
               FROM identity_commands"""
        ).fetchall(),
        "shares": tx.execute("SELECT * FROM project_shares").fetchall() if sharing else [],
        "drafts": tx.execute("SELECT * FROM private_drafts").fetchall() if sharing else [],
    }


@pytest.mark.parametrize("baseline", [0, 1, 2], ids=["empty", "T01", "T02"])
def test_upgrade_keeps_identity_and_history(upgrade, credentials, baseline):
    dsn, install = upgrade
    password, digest = credentials
    if baseline:
        install(baseline)
        with db.transaction(dsn) as tx:
            org, owner = legacy_data(tx, digest, sharing=baseline == 2)
            before = history(tx, sharing=baseline == 2)

    assert "003_accounts.sql" in install(3)
    assert db.migrate(dsn) == []
    with db.transaction(dsn) as tx:
        assert tx.execute("SELECT * FROM sessions").fetchone() is None
        rows = tx.execute(
            """SELECT a.login_key, a.enabled, a.password_hash = %s AS hash_preserved, m.role, m.status
               FROM accounts a JOIN org_memberships m ON m.account_id = a.id ORDER BY a.login_key""", (digest,),
        ).fetchall()
        if not baseline:
            assert rows == []
            return
        assert history(tx, sharing=True) == before
        assert [tuple(row.values()) for row in rows] == [
            ("disabled", False, True, "member", "suspended"),
            ("member", True, True, "member", "active"),
            ("strasse", True, True, "owner", "active"),
        ]
        assert tx.execute(
            """SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema()
               AND table_name = 'actors' AND column_name IN ('password_hash', 'is_admin')"""
        ).fetchone() is None
        assert open_session(tx, "disabled", password, None) is None
        session = find_session(tx, open_session(tx, "  STRASSE  ", password, None))
        assert session.actor.id == owner and session.actor.org_id == org
        assert session.is_admin and session.role == "owner"
        assert session.actor_version == 3


@pytest.mark.parametrize("mutation", [
    "UPDATE actors SET slug = 'STRASSE' WHERE slug = 'member'",
    "UPDATE actors SET is_admin = false",
    "UPDATE actors SET enabled = false WHERE is_admin",
    "UPDATE actors SET is_admin = true WHERE slug = 'member'",
    "INSERT INTO organizations (slug, name) VALUES ('empty-org', '空组织')",
])
def test_ambiguous_upgrade_rolls_back_every_change(upgrade, credentials, mutation):
    dsn, install = upgrade
    _, digest = credentials
    install(1)
    with db.transaction(dsn) as tx:
        legacy_data(tx, digest)
        tx.execute(mutation)
        before = history(tx, sharing=False)
    with pytest.raises(RuntimeError) as error:
        install(3)
    assert digest not in str(error.value)
    if "STRASSE" in mutation:
        assert "STRASSE" in str(error.value) and "Ｓtraße" in str(error.value)
    else:
        assert "管理员" in str(error.value)
    with db.transaction(dsn) as tx:
        assert history(tx, sharing=False) == before
        assert tx.execute("SELECT 1 FROM sessions").fetchone()
        assert tx.execute("SELECT 1 FROM actors WHERE password_hash = %s", (digest,)).fetchone()
        assert tx.execute("SELECT 1 FROM schema_migrations WHERE filename >= '002'").fetchone() is None
        assert tx.execute("SELECT to_regclass('accounts') AS name").fetchone()["name"] is None


def test_team_upgrade_keeps_membership_shares_and_live_m1_sessions(upgrade, credentials):
    from worklore.identity.policy import project_scope

    dsn, install = upgrade
    password, digest = credentials
    install(2)
    with db.transaction(dsn) as tx:
        org, owner = legacy_data(tx, digest, sharing=True)
        before = history(tx, sharing=True)
        member = tx.execute("SELECT membership_id, project_id FROM project_members").fetchone()
        assistant = tx.execute("SELECT id FROM actors WHERE owner_id=%s", (owner,)).fetchone()["id"]
    install(6)
    with db.transaction(dsn) as tx:
        cookie = open_session(tx, "STRASSE", password, None)
        session = find_session(tx, cookie)
        assert session.actor.id == owner
    assert install(9) == ["007_membership_lifecycle.sql", "008_project_roles.sql", "009_agent_registry.sql"]
    assert install(9) == []
    with db.transaction(dsn) as tx:
        assert find_session(tx, cookie) == session
        assert tx.execute("SELECT id FROM actors WHERE owner_id=%s", (owner,)).fetchall() == [{"id": assistant}]
        scope = project_scope(tx, org, owner, member["project_id"], "share")
        assert scope["membership_id"] == member["membership_id"]
        assert scope["roles"] == ["owner"] and not scope["frozen"]
        assert tx.execute("SELECT * FROM private_drafts").fetchall() == before["drafts"]
        assert tx.execute("SELECT * FROM project_shares").fetchall() == before["shares"]
        assert tx.execute(
            """SELECT command_id, actor_id, authorization_role, authorization_actor_version, applied_at
               FROM identity_commands"""
        ).fetchall() == before["audit"]
        assert not tx.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() "
            "AND table_name='project_members' AND column_name='role'"
        ).fetchone()


def test_actor_and_session_bindings_require_the_right_human(upgrade, credentials):
    dsn, install = upgrade
    install(1)
    with db.transaction(dsn) as tx:
        legacy_data(tx, credentials[1])
    assert "003_accounts.sql" in install(3)
    with db.transaction(dsn) as tx:
        for slug in ("assistant", "member"):
            with pytest.raises(psycopg.errors.ForeignKeyViolation), tx.transaction():
                tx.execute(
                    """INSERT INTO sessions (token_hash, account_id, actor_id, csrf_token, expires_at)
                       SELECT sha256('test'::bytea), c.id, a.id, 'test', now() + interval '1 hour'
                       FROM accounts c CROSS JOIN actors a WHERE c.login_key = 'strasse' AND a.slug = %s""",
                    (slug,),
                )
        tx.execute("UPDATE org_memberships SET status = 'removed' WHERE role = 'member'")
        with pytest.raises(psycopg.errors.ForeignKeyViolation), tx.transaction():
            tx.execute(
                """INSERT INTO org_memberships (account_id, actor_id, org_id, role)
                   SELECT c.id, a.id, a.org_id, 'member' FROM actors a CROSS JOIN accounts c
                   WHERE a.slug = 'assistant' AND c.login_key = 'member'"""
            )
