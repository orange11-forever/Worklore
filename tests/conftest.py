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
    if not name.endswith("_test"):
        pytest.fail("Test database name must end with _test", pytrace=False)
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
        form = {"csrf_token": self.csrf(self.home(username))} | fields
        return self.clients[username].post(path, data=form, follow_redirects=False)

    @staticmethod
    def csrf(response):
        return response.text.split('name="csrf-token" content="', 1)[1].split('"', 1)[0]


@pytest.fixture
def case(test_dsn):
    from worklore.app import create_app
    from worklore.db import migrate
    from worklore.identity.pilot import seed_pilot
    from worklore.identity.session import hash_password

    app = create_app(dsn=test_dsn)
    migrate(test_dsn)
    with psycopg.connect(test_dsn) as tx:
        tx.execute("TRUNCATE organizations CASCADE")
    with app.state.transaction() as tx:
        seed_pilot(tx, PILOT_PASSWORDS["lin"], PILOT_PASSWORDS["chen"])
        tx.execute(
            """
            INSERT INTO actors (org_id, kind, slug, display_name, password_hash)
            SELECT id, 'human', 'guest', '访客', %s FROM organizations WHERE slug = 'pilot'
            """,
            (hash_password(PILOT_PASSWORDS["guest"]),),
        )
    return IdentityCase(app)
