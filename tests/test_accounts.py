import re
from concurrent.futures import ThreadPoolExecutor
from secrets import token_urlsafe
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

PASSWORD = token_urlsafe(18)
REPLACEMENT = token_urlsafe(18)


@pytest.fixture
def account_app(fresh_dsn, monkeypatch):
    from worklore.app import create_app

    monkeypatch.setenv("WORKLORE_ALLOW_REGISTRATION", "true")
    return create_app(dsn=fresh_dsn)


def hidden_fields(page, action):
    assert page.status_code == 200
    assert "no-store" in page.headers["cache-control"]
    form = page.text.split(f'action="{action}"', 1)[1].split("</form>", 1)[0]
    return dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', form))


def signup_form(client, username="qing"):
    return hidden_fields(client.get("/register"), "/accounts") | {
        "username": username,
        "display_name": "韩青",
        "password": PASSWORD,
    }


def login(client, username="qing", password=PASSWORD):
    csrf = client.get("/").text.split('name="csrf-token" content="', 1)[1].split('"', 1)[0]
    return client.post(
        "/session", data={"csrf_token": csrf, "username": username, "password": password},
        follow_redirects=False,
    )


def post(client, action, fields):
    return client.post(action, data=fields, follow_redirects=False)


def test_signup_without_seed(account_app):
    client = TestClient(account_app)
    form = signup_form(client, "  ＱinG  ") | {
        "role": "owner", "is_admin": "true", "org_id": str(uuid4()),
    }
    result = post(client, "/accounts", form)
    assert result.status_code == 303 and result.headers["location"] == "/?registered=1"
    assert "worklore_session" not in client.cookies
    assert client.get("/").status_code == 401
    with account_app.state.transaction() as tx:
        memberships = tx.execute("SELECT * FROM org_memberships").fetchall()
        assert memberships == []
        assert tx.execute("SELECT id FROM actors").fetchall() == []
        account = tx.execute("SELECT login_key, password_hash FROM accounts").fetchone()
        assert account["login_key"] == "qing"
        assert account["password_hash"].startswith("$argon2id$")
    assert login(client).status_code == 303
    home = client.get("/")
    assert home.url.path == "/organizations"
    assert 'href="/invitations/accept"' in home.text
    assert 'href="/private"' not in home.text
    assert "韩青" in client.get("/account").text


def test_concurrent_duplicate_login(account_app):
    start = Barrier(2)

    def signup(username):
        client = TestClient(account_app)
        form = signup_form(client, username)
        start.wait(timeout=10)
        return post(client, "/accounts", form).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(signup, ["  Straße ", "ＳＴＲＡＳＳＥ"]))
    assert sorted(statuses) == [303, 409]
    with account_app.state.transaction() as tx:
        created_count = tx.execute("SELECT count(*) AS n FROM accounts").fetchone()["n"]
        assert created_count == 1


def test_password_rotation(account_app):
    client, other = TestClient(account_app), TestClient(account_app)
    assert post(client, "/accounts", signup_form(client)).status_code == 303
    assert login(client).status_code == 303
    assert login(other).status_code == 303
    path = "/account/password"
    fields = hidden_fields(client.get("/account"), path) | {"current": PASSWORD, "replacement": REPLACEMENT}
    assert post(client, path, fields | {"current": REPLACEMENT}).status_code == 403
    assert post(client, path, fields | {"replacement": "x" * 11}).status_code == 422
    assert client.get("/account").status_code == other.get("/account").status_code == 200
    result = post(client, path, fields)
    assert result.status_code == 303 and result.headers["location"] == "/?password_changed=1"
    assert "worklore_session" not in client.cookies
    old_session_status = other.get("/").status_code
    assert old_session_status == 401
    with account_app.state.transaction() as tx:
        assert tx.execute("SELECT credential_version FROM accounts").fetchone()["credential_version"] == 2
        assert tx.execute("SELECT 1 FROM sessions").fetchone() is None
    assert login(other).status_code == 401
    assert login(client, password=REPLACEMENT).status_code == 303


def test_concurrent_password_rotation_invalidates_waiting_session(account_app):
    clients = [TestClient(account_app), TestClient(account_app)]
    assert post(clients[0], "/accounts", signup_form(clients[0])).status_code == 303
    for client in clients:
        assert login(client).status_code == 303
    start = Barrier(2)

    def rotate(client):
        path = "/account/password"
        fields = hidden_fields(client.get("/account"), path) | {
            "current": PASSWORD, "replacement": token_urlsafe(18),
        }
        start.wait(timeout=10)
        return post(client, path, fields).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(rotate, clients)) == [303, 401]
    for client in clients:
        assert client.get("/").status_code == 401
    with account_app.state.transaction() as tx:
        assert tx.execute("SELECT credential_version FROM accounts").fetchone()["credential_version"] == 2


def test_wrong_current_password_allows_retry_without_echo(account_app):
    client = TestClient(account_app, headers={"accept": "text/html"})
    assert post(client, "/accounts", signup_form(client)).status_code == 303
    assert login(client).status_code == 303
    path = "/account/password"
    fields = hidden_fields(client.get("/account"), path)
    failed = post(client, path, fields | {"current": REPLACEMENT, "replacement": PASSWORD})
    assert failed.status_code == 403
    assert PASSWORD not in failed.text and REPLACEMENT not in failed.text
    assert f'action="{path}"' in failed.text
    assert 'role="alert"' in failed.text
    assert post(client, path, fields | {"current": PASSWORD, "replacement": REPLACEMENT}).status_code == 303


def test_password_attempts_follow_the_authenticated_account_across_devices(case):
    first = TestClient(case.app)
    second = TestClient(case.app, client=("192.0.2.17", 50123))
    assert case.login("chen", client=first).status_code == 303
    assert case.login("chen", client=second).status_code == 303
    assert case.login("lin").status_code == 303
    path = "/account/password"

    def form(client, current):
        return hidden_fields(client.get("/account"), path) | {"current": current, "replacement": REPLACEMENT}

    wrong = form(first, PASSWORD)
    valid = form(second, case.passwords["chen"])
    assert post(first, path, wrong | {"csrf_token": "invalid"}).status_code == 403
    assert post(first, path, wrong | {"context_version": 999}).status_code == 409
    for _ in range(8):
        assert post(first, path, wrong | {"command_id": str(uuid4())}).status_code == 403
    assert post(second, path, valid).status_code == 429
    assert case.login("chen").status_code == 303
    assert post(first, path, wrong).status_code == 429
    owner = case.clients["lin"]
    assert post(owner, path, form(owner, case.passwords["lin"])).status_code == 303
    with case.app.state.transaction() as tx:
        tx.execute("UPDATE credential_attempts SET expires_at = clock_timestamp()")
    assert post(second, path, valid).status_code == 303


def test_registration_disabled_blocks_existing_form(account_app, monkeypatch):
    client = TestClient(account_app)
    assert 'href="/register"' in client.get("/").text
    form = signup_form(client)
    monkeypatch.setenv("WORKLORE_ALLOW_REGISTRATION", "false")
    assert 'href="/register"' not in client.get("/").text
    assert client.get("/register").status_code == 403
    assert post(client, "/accounts", form).status_code == 403
    with account_app.state.transaction() as tx:
        assert tx.execute("SELECT 1 FROM accounts").fetchone() is None


def test_signed_in_browser_cannot_submit_an_older_registration_form(case, monkeypatch):
    monkeypatch.setenv("WORKLORE_ALLOW_REGISTRATION", "true")
    client = TestClient(case.app)
    form = signup_form(client)
    assert case.login("lin", client=client).status_code == 303
    actor = case.me("lin")
    assert post(client, "/accounts", form).status_code == 409
    assert client.get("/register", follow_redirects=False).status_code == 409
    assert case.me("lin") == actor
    with case.app.state.transaction() as tx:
        assert tx.execute("SELECT id FROM accounts WHERE login_key = 'qing'").fetchone() is None


def test_signup_csrf_and_replay(account_app):
    client, stranger = TestClient(account_app), TestClient(account_app)
    form = signup_form(client)
    assert post(stranger, "/accounts", form).status_code == 403
    assert post(client, "/accounts", form | {"csrf_token": "wrong"}).status_code == 403
    assert post(client, "/accounts", form).status_code == 303
    assert post(client, "/accounts", form).status_code == 303
    assert post(client, "/accounts", form | {"username": "ning"}).status_code == 409
    assert post(client, "/accounts", form | {"password": REPLACEMENT}).status_code == 409
    with account_app.state.transaction() as tx:
        assert tx.execute("SELECT login_key FROM accounts").fetchall() == [{"login_key": "qing"}]


def test_signup_form_requires_issuing_session_and_expires_on_server(account_app):
    client, stranger = TestClient(account_app), TestClient(account_app)
    form = signup_form(client)
    foreign = signup_form(stranger) | {"command_id": form["command_id"]}
    assert post(stranger, "/accounts", foreign).status_code == 403
    with account_app.state.transaction() as tx:
        tx.execute("UPDATE registration_forms SET expires_at = clock_timestamp() WHERE command_id = %s",
                   (form["command_id"],))
    assert post(client, "/accounts", form).status_code == 403
    assert post(client, "/accounts", signup_form(client)).status_code == 303


def test_signup_validation_does_not_reflect_password(account_app):
    client = TestClient(account_app)
    form = signup_form(client)
    for invalid in ({"password": "x" * 11}, {"password": "x" * 1025}, {"display_name": " "}, {"username": " "}):
        fields = form | invalid
        result = post(client, "/accounts", fields)
        assert result.status_code == 422
        assert fields["password"] not in result.text
    assert post(client, "/accounts", form).status_code == 303
    assert post(client, "/accounts", signup_form(client, "ning")).status_code == 303
    with account_app.state.transaction() as tx:
        assert tx.execute("SELECT display_name FROM accounts").fetchall() == [{"display_name": "韩青"}] * 2


def test_failed_attempt_limits_use_normalized_login(account_app):
    client = TestClient(account_app)
    for _ in range(8):
        assert login(client).status_code == 401
    assert login(client, " ＱING ").status_code == 429
    assert login(client, "ning").status_code == 401
    for _ in range(8):
        form = signup_form(client) | {"password": "x"}
        assert post(client, "/accounts", form).status_code == 422
    assert post(client, "/accounts", signup_form(client, "Ｑing")).status_code == 429
    with account_app.state.transaction() as tx:
        tx.execute("UPDATE credential_attempts SET expires_at = clock_timestamp()")
    assert post(client, "/accounts", signup_form(client)).status_code == 303
    assert login(client).status_code == 303


def test_profile_update_does_not_change_roles_or_other_accounts(case):
    assert case.login("chen").status_code == 303
    client = case.clients["chen"]
    path = "/account/profile"
    fields = hidden_fields(client.get("/account"), path) | {
        "display_name": "  陈青  ", "role": "owner", "is_admin": "true", "username": "lin",
    }
    with case.app.state.transaction() as tx:
        owner = tx.execute("SELECT id FROM accounts WHERE login_key = 'lin'").fetchone()
        fields["account_id"] = str(owner["id"])
    assert post(client, path, fields | {"csrf_token": "invalid"}).status_code == 403
    assert post(client, path, fields | {"context_version": 999}).status_code == 409
    assert post(client, path, fields).status_code == 303
    assert post(client, path, fields).status_code == 303
    assert post(client, path, fields | {"display_name": "陈舟"}).status_code == 409
    assert post(client, path, fields | {"command_id": str(uuid4())}).status_code == 409
    assert client.get("/org/agents").status_code == 404
    assert "陈青" in client.get("/account").text
    with case.app.state.transaction() as tx:
        assert tx.execute("SELECT display_name FROM accounts WHERE id = %s", (owner["id"],)).fetchone() == {
            "display_name": "林悦",
        }
        row = tx.execute(
            """SELECT m.role, h.display_name
               FROM accounts a JOIN org_memberships m ON m.account_id = a.id
               JOIN actors h ON h.id = m.actor_id WHERE a.login_key = 'chen'"""
        ).fetchone()
        assert row == {"role": "member", "display_name": "陈青"}


def test_profile_syncs_across_organizations_preserving_removed_identity_and_roles(case):
    from worklore.identity.accounts import add_member
    from worklore.organizations.workspaces import create_org

    assert case.login("chen").status_code == 303
    client = case.clients["chen"]
    with case.app.state.transaction() as tx:
        account = tx.execute("SELECT id FROM accounts WHERE login_key = 'chen'").fetchone()["id"]
        owner = tx.execute("SELECT id FROM accounts WHERE login_key = 'lin'").fetchone()["id"]
        create_org(tx, account, "研究组", uuid4())
        team = create_org(tx, owner, "设计组", uuid4())
        former = add_member(tx, account, team, "member")
        tx.execute("UPDATE org_memberships SET status = 'removed' WHERE id = %s", (former,))
        add_member(tx, account, team, "admin")

    path = "/account/profile"
    fields = hidden_fields(client.get("/account"), path) | {"display_name": "陈青", "role": "owner"}
    assert post(client, path, fields).status_code == 303
    with case.app.state.transaction() as tx:
        members = tx.execute(
            """SELECT o.name, m.role, m.status, a.display_name FROM org_memberships m
               JOIN organizations o ON o.id = m.org_id JOIN actors a ON a.id = m.actor_id
               WHERE m.account_id = %s""", (account,),
        ).fetchall()
    assert {(m["name"], m["role"], m["status"], m["display_name"]) for m in members} == {
        ("试点团队", "member", "active", "陈青"),
        ("研究组", "owner", "active", "陈青"),
        ("设计组", "member", "removed", "陈舟"),
        ("设计组", "admin", "active", "陈青"),
    }


def test_revoke_only_my_other_sessions_and_replay(case):
    assert case.login("lin").status_code == 303
    assert case.login("chen").status_code == 303
    other = case.clients["lin"]
    assert case.login("lin").status_code == 303
    client = case.clients["lin"]
    path = "/account/sessions/revoke"
    fields = hidden_fields(client.get("/account"), path)
    assert post(client, path, fields | {"csrf_token": "invalid"}).status_code == 403
    assert other.get("/").status_code == 200
    assert post(client, path, fields).status_code == 303
    assert other.get("/").status_code == 401
    assert client.get("/").status_code == 200
    assert case.home("chen").status_code == 200
    assert case.login("lin").status_code == 303
    assert post(client, path, fields).status_code == 303
    assert case.home("lin").status_code == 200
