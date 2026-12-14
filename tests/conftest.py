import os
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import psycopg
import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

PILOT_PASSWORDS = {
    "lin": "test-Lin-pilot-passphrase",
    "chen": "test-Chen-pilot-passphrase",
    "guest": "test-Guest-pilot-passphrase",
}


@pytest.fixture(scope="session")
def runner_image():
    from worklore.verification.runner import build_image
    build_image()


@pytest.fixture(scope="session")
def test_dsn():
    dsn = os.environ["WORKLORE_TEST_DATABASE_URL"]
    name = conninfo_to_dict(dsn).get("dbname", "")
    business_name = conninfo_to_dict(os.getenv("WORKLORE_DATABASE_URL", "")).get("dbname")
    if not name.endswith("_test") or name == business_name:
        pytest.fail("Use a separate test database whose name ends with _test", pytrace=False)
    with psycopg.connect(dsn) as tx:
        actual_name = tx.execute("SELECT current_database()").fetchone()[0]
        if actual_name != name:
            pytest.fail("Connected database does not match the test DSN", pytrace=False)
    return dsn


class IdentityCase:
    passwords = PILOT_PASSWORDS

    def __init__(self, app):
        self.app = app
        self.clients = {}

    def login(self, username, *, client=None, **fields):
        client = client or TestClient(self.app)
        login = client.get("/")
        token = self.csrf(login)
        form = {"username": username, "password": PILOT_PASSWORDS[username], "csrf_token": token}
        response = client.post("/session", data=form | fields, follow_redirects=False)
        if response.status_code == 303:
            self.clients[username] = client
        return response

    def home(self, username):
        return self.clients[username].get("/")

    def me(self, username):
        home = self.home(username)
        assert home.status_code == 200
        return home.text.split('data-actor-id="', 1)[1].split('"', 1)[0]

    def logout(self, username, *, csrf=True):
        headers = {"X-CSRF-Token": self.csrf(self.home(username))} if csrf else {}
        return self.clients[username].delete("/session", headers=headers)

    def home_status(self, *usernames):
        return tuple(self.home(username).status_code for username in usernames)

    def post(self, username, path, **fields):
        home = self.home(username)
        form = {
            "csrf_token": self.csrf(home),
            "context_version": home.text.split('data-context-version="', 1)[1].split('"', 1)[0],
        } | fields
        return self.clients[username].post(path, data=form, follow_redirects=False)

    @staticmethod
    def csrf(response):
        return response.text.split('name="csrf-token" content="', 1)[1].split('"', 1)[0]


@pytest.fixture
def fresh_dsn(test_dsn):
    from worklore.db import migrate

    migrate(test_dsn)
    with psycopg.connect(test_dsn) as tx:
        tx.execute("TRUNCATE organizations, accounts, sessions CASCADE")
        if tx.execute("SELECT to_regclass('credential_attempts')").fetchone()[0]:
            tx.execute("TRUNCATE credential_attempts")
    return test_dsn


@pytest.fixture(params=["empty", "T02"])
def fresh_workspace(test_dsn, request, monkeypatch):
    """Run the same onboarding on an empty schema and beside unrelated legacy data."""
    from worklore import db
    from worklore.app import create_app
    from worklore.identity.accounts import hash_password

    monkeypatch.setenv("WORKLORE_ALLOW_REGISTRATION", "true")
    schema = "onboarding_" + uuid4().hex
    with db.transaction(test_dsn) as tx:
        tx.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    dsn = make_conninfo(test_dsn, options=f"-csearch_path={schema}")
    try:
        if request.param == "T02":
            legacy = [p for p in db._migration_paths() if p.name[:3] <= "002"]
            with monkeypatch.context() as patch:
                patch.setattr(db, "_migration_paths", lambda: legacy)
                db.migrate(dsn)
            with db.transaction(dsn) as tx:
                old_org = tx.execute(
                    "INSERT INTO organizations (slug, name) VALUES ('legacy', '历史组织') RETURNING id"
                ).fetchone()["id"]
                old_actor = tx.execute(
                    """INSERT INTO actors (org_id, kind, slug, display_name, password_hash, is_admin)
                       VALUES (%s, 'human', 'legacy', '旧成员', %s, true) RETURNING id""",
                    (old_org, hash_password(token_urlsafe(24))),
                ).fetchone()["id"]
                old_project = tx.execute(
                    "INSERT INTO projects(org_id, slug, name) VALUES (%s, 'old', '旧项目') RETURNING id", (old_org,)
                ).fetchone()["id"]
                old_link = tx.execute(
                    """INSERT INTO project_members(project_id, org_id, actor_id, role)
                       VALUES (%s,%s,%s,'owner') RETURNING membership_id""", (old_project, old_org, old_actor),
                ).fetchone()["membership_id"]
        db.migrate(dsn)
        assert db.migrate(dsn) == []
        app = create_app(dsn=dsn)
        if request.param == "T02":
            with app.state.transaction() as tx:
                assert tx.execute(
                    """SELECT m.membership_id, r.role FROM project_members m
                       JOIN project_role_assignments r USING (org_id, project_id, actor_id)
                       WHERE m.project_id=%s AND m.actor_id=%s""", (old_project, old_actor),
                ).fetchone() == {"membership_id": old_link, "role": "owner"}
                assert tx.execute(
                    "SELECT count(*) n FROM actors WHERE kind='personal' AND owner_id=%s", (old_actor,),
                ).fetchone()["n"] == 1
        yield app
    finally:
        with db.transaction(test_dsn) as tx:
            tx.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def case(fresh_dsn):
    from worklore.app import create_app
    from worklore.identity.accounts import add_member, create_account
    from worklore.identity.pilot import seed_pilot

    app = create_app(dsn=fresh_dsn)
    with app.state.transaction() as tx:
        seed_pilot(tx, PILOT_PASSWORDS["lin"], PILOT_PASSWORDS["chen"])
        guest = create_account(tx, "guest", "访客", PILOT_PASSWORDS["guest"])
        org_id = tx.execute("SELECT id FROM organizations WHERE slug = 'pilot'").fetchone()["id"]
        add_member(tx, guest, org_id, "member", slug="guest")
    return IdentityCase(app)


@pytest.fixture
def approved(case, runner_image, monkeypatch, tmp_path):
    from tests.fakes.repository import LocalRepository
    from tests.test_approval import ReviewCase

    scenario = ReviewCase(case, monkeypatch, tmp_path)
    scenario.verify()
    scope = scenario.approve()
    return scenario, scope, LocalRepository(scope, tmp_path)
