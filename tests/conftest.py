import os
from pathlib import Path

import psycopg
import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

PILOT_PASSWORDS = {
    "lin": "test-Lin-pilot-passphrase",
    "chen": "test-Chen-pilot-passphrase",
    "guest": "test-Guest-pilot-passphrase",
}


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
