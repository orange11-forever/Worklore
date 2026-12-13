from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

PRIVATE_NOTE = "仅本人可见的计划 12-ABC"


class SharingCase:
    def __init__(self, identity):
        self.identity = identity
        self.transaction = identity.app.state.transaction
        for user in ("lin", "chen"):
            assert identity.login(user).status_code == 303
        with self.transaction() as tx:
            self.project_id = tx.execute("SELECT id FROM projects").fetchone()["id"]
            self.other_project_id = tx.execute(
                """INSERT INTO projects (org_id, slug, name)
                   SELECT id, 'other', '其他项目' FROM organizations RETURNING id"""
            ).fetchone()["id"]
            tx.execute(
                """WITH member AS (
                       INSERT INTO project_members (project_id, org_id, actor_id)
                       SELECT %s, org_id, id FROM actors WHERE slug = 'lin'
                       RETURNING project_id, org_id, actor_id
                   )
                   INSERT INTO project_role_assignments (project_id, org_id, actor_id, role)
                   SELECT project_id, org_id, actor_id, 'owner' FROM member""",
                (self.other_project_id,),
            )

    def post(self, user, path, **fields):
        return self.identity.post(user, path, **({
            "command_id": str(uuid4()), "expected_version": 1,
        } | fields))

    def create(self, user):
        result = self.post(user, "/drafts", goal="增加筛选", checks="空结果有提示",
                           technical_agreement="保留原排序", private_note=PRIVATE_NOTE)
        assert result.status_code == 303
        return result.headers["location"].split("draft_id=")[1]

    def private(self, user, **params):
        return self.identity.clients[user].get("/private", params=params)

    def read_foreign_draft(self):
        return self.private("lin", draft_id=self.foreign_id)

    def publish_foreign_draft(self):
        return self.post("lin", "/shares", draft_id=self.foreign_id, project_id=str(self.other_project_id),
                         fields=["goal"], preview_token="invalid")

    def preview(self, draft_id, *, fields=None, project_id=None):
        return self.private("lin", draft_id=draft_id, project_id=project_id or self.project_id,
                            fields=fields or ["goal", "checks"])

    @staticmethod
    def preview_input(preview, name):
        preview_section = preview.text.split('id="share-preview"', 1)[1]
        return preview_section.split(f'name="{name}" value="', 1)[1].split('"', 1)[0]

    def share(self, draft_id, preview, *, user="lin", **fields):
        return self.post(user, "/shares", **({
            "draft_id": draft_id, "project_id": str(self.project_id), "fields": ["goal", "checks"],
            "preview_token": self.preview_input(preview, "preview_token"),
            "command_id": self.preview_input(preview, "command_id"),
        } | fields))

    def shared_fields(self):
        with self.transaction() as tx:
            return set(tx.execute("SELECT fields FROM project_shares").fetchone()["fields"])

    def assistant(self, slug="lin-assistant"):
        from worklore.identity.session import Actor

        with self.transaction() as tx:
            return Actor(**tx.execute(
                "SELECT id, org_id, kind, owner_id FROM actors WHERE slug = %s", (slug,),
            ).fetchone())

    def grant(self, draft_id, *, fields=None, decision="allow", call_limit=2, assistant=None, **overrides):
        assistant = assistant or self.assistant()
        return self.post("lin", "/grants", **({
            "draft_id": draft_id, "project_id": str(self.project_id), "assistant_id": str(assistant.id),
            "fields": ["goal"] if fields is None else fields,
            "decision": decision, "minutes": 30, "call_limit": call_limit,
        } | overrides))

    def latest_grant(self):
        with self.transaction() as tx:
            return tx.execute("SELECT id FROM private_grants ORDER BY created_at DESC LIMIT 1").fetchone()["id"]

    def revoke(self, grant_id, **fields):
        return self.post("lin", f"/grants/{grant_id}/revoke", **fields)

    def snapshot(self):
        with self.transaction() as tx:
            return tx.execute("SELECT * FROM project_shares").fetchone()

    def leave_project(self):
        with self.transaction() as tx:
            return tx.execute(
                """DELETE FROM project_members m USING project_role_assignments r
                   WHERE m.project_id = %s AND m.actor_id = (SELECT id FROM actors WHERE slug = 'lin')
                     AND r.project_id = m.project_id AND r.actor_id = m.actor_id
                   RETURNING m.project_id, m.org_id, m.actor_id, r.role""", (self.project_id,),
            ).fetchone()

    def rejoin_project(self, membership):
        with self.transaction() as tx:
            tx.execute("""INSERT INTO project_members (project_id, org_id, actor_id)
                          VALUES (%(project_id)s, %(org_id)s, %(actor_id)s)""", membership)
            tx.execute("""INSERT INTO project_role_assignments (project_id, org_id, actor_id, role)
                          VALUES (%(project_id)s, %(org_id)s, %(actor_id)s, %(role)s)""", membership)

    def read_delegated(self, draft_id, *, assistant=None, project_id=None, **command):
        from worklore.identity.policy import read_delegated_fields

        with self.transaction() as tx:
            return read_delegated_fields(tx, assistant or self.assistant(), draft_id,
                                         project_id or self.project_id, **command)


@pytest.fixture
def sharing(case):
    return SharingCase(case)


def test_cross_project_draft_reference(sharing):
    case = sharing
    case.foreign_id = case.create("chen")
    assert case.read_foreign_draft().status_code == 404
    assert case.publish_foreign_draft().status_code == 404
    assert PRIVATE_NOTE not in case.read_foreign_draft().text
    assert PRIVATE_NOTE not in case.private("lin").text
    with case.transaction() as tx:
        denial = tx.execute("SELECT action, reason FROM private_denials").fetchall()
    assert {tuple(row.values()) for row in denial} == {
        ("draft.read", "draft_unavailable"), ("share.publish", "draft_unavailable"),
    }


def test_allowlist_share(sharing):
    case = sharing
    draft_id = case.create("lin")
    preview = case.preview(draft_id)
    assert preview.status_code == 200
    assert "产品研发试点" in preview.text
    preview_only = preview.text.split('id="share-preview"', 1)[1].split("</section>", 1)[0]
    assert "增加筛选" in preview_only and "空结果有提示" in preview_only
    assert "保留原排序" not in preview_only and PRIVATE_NOTE not in preview_only
    assert case.preview(draft_id, fields=["private_note"]).status_code == 422
    assert case.share(draft_id, preview, fields=["technical_agreement"]).status_code == 403
    assert case.share(draft_id, preview, csrf_token="wrong").status_code == 403
    assert case.share(draft_id, preview).status_code == 303
    assert case.share(draft_id, preview).status_code == 303
    assert case.share(draft_id, preview, fields=["technical_agreement"]).status_code == 409
    assert case.shared_fields() == {"goal", "checks"}
    recipient = case.private("chen")
    assert "增加筛选" in recipient.text and "空结果有提示" in recipient.text
    assert "保留原排序" not in recipient.text and PRIVATE_NOTE not in recipient.text
    with case.transaction() as tx:
        assert tx.execute("SELECT count(*) AS count FROM project_shares").fetchone()["count"] == 1
        receipt = tx.execute("SELECT * FROM command_receipts WHERE action = 'share.publish'").fetchone()
    assert receipt["result_id"] == case.snapshot()["id"]
    assert receipt["authority"]["project_id"] == str(case.project_id)
    assert receipt["authority"]["membership_id"]
    assert PRIVATE_NOTE not in str(receipt)


def test_preview_cannot_publish_changed_fields(sharing):
    draft_id = sharing.create("lin")
    preview = sharing.preview(draft_id)

    tampered = sharing.share(draft_id, preview, fields=["technical_agreement"])
    assert tampered.status_code in (403, 409)
    assert sharing.share(draft_id, preview, project_id=str(sharing.other_project_id)).status_code in (403, 409)
    assert sharing.share(draft_id, preview, expected_version=2).status_code in (403, 409)
    assert sharing.share(draft_id, preview, user="chen").status_code == 404
    assert sharing.share(sharing.create("chen"), preview, user="chen").status_code in (403, 409)
    assert sharing.snapshot() is None

    assert sharing.identity.login("lin").status_code == 303
    assert sharing.share(draft_id, preview).status_code in (403, 409)
    assert sharing.snapshot() is None
    assert sharing.share(draft_id, sharing.preview(draft_id), fields=["checks", "goal"]).status_code == 303


def test_direct_publish_requires_preview_and_reuses_http_command(sharing):
    from worklore.briefs.sharing import PublicationProof, publish
    from worklore.identity.session import SESSION_COOKIE, find_session

    draft_id = UUID(sharing.create("lin"))
    cookie = sharing.identity.clients["lin"].cookies.get(SESSION_COOKIE)
    with pytest.raises(HTTPException) as denied, sharing.transaction() as tx:
        session = find_session(tx, cookie)
        publish(tx, session.actor, draft_id, ["goal", "checks"], sharing.project_id)
    assert denied.value.status_code == 403
    assert sharing.snapshot() is None

    preview = sharing.preview(draft_id)
    proof = PublicationProof(
        cookie, UUID(sharing.preview_input(preview, "command_id")), 1,
        sharing.preview_input(preview, "preview_token"),
    )
    with sharing.transaction() as tx:
        share_id = publish(tx, session.actor, draft_id, ["goal", "checks"], sharing.project_id, proof=proof)
    with sharing.transaction() as tx:
        assert publish(tx, session.actor, draft_id, ["checks", "goal"], sharing.project_id, proof=proof) == share_id
    assert sharing.share(str(draft_id), preview).status_code == 303
    with pytest.raises(HTTPException) as conflict, sharing.transaction() as tx:
        publish(tx, session.actor, draft_id, ["technical_agreement"], sharing.project_id, proof=proof)
    assert conflict.value.status_code == 409
    assert sharing.identity.logout("lin").status_code == 204
    assert sharing.identity.login("lin").status_code == 303
    assert sharing.share(str(draft_id), preview).status_code == 403
    with pytest.raises(HTTPException) as ended, sharing.transaction() as tx:
        publish(tx, session.actor, draft_id, ["checks", "goal"], sharing.project_id, proof=proof)
    assert ended.value.status_code == 403
    with sharing.transaction() as tx:
        receipts = tx.execute("SELECT result_id FROM command_receipts WHERE action = 'share.publish'").fetchall()
        assert receipts == [{"result_id": share_id}]
        assert tx.execute("SELECT id FROM project_shares").fetchall() == [{"id": share_id}]


@pytest.mark.parametrize("has_membership", [True, False])
def test_legacy_share_receipt_replays_after_preview_key_rotation(sharing, monkeypatch, has_membership):
    from worklore.briefs import sharing as sharing_module

    draft_id = sharing.create("lin")
    preview = sharing.preview(draft_id)
    pending = sharing.preview(draft_id)
    assert sharing.share(draft_id, preview).status_code == 303
    old_copy = sharing.snapshot()
    command_id = sharing.preview_input(preview, "command_id")
    obsolete = ["preview_digest"] if has_membership else ["preview_digest", "membership_id"]
    monkeypatch.setattr(sharing_module, "_PREVIEW_KEY", b"different preview signing key")
    assert sharing.share(draft_id, preview, preview_token="0" * 64).status_code == 403
    assert sharing.share(draft_id, preview).status_code == 303
    with sharing.transaction() as tx:
        legacy = tx.execute(
            "UPDATE command_receipts SET authority = authority - %s::text[] WHERE command_id = %s RETURNING *",
            (obsolete, command_id),
        ).fetchone()
    assert sharing.share(draft_id, pending).status_code == 403
    assert sharing.share(draft_id, preview, csrf_token="wrong").status_code == 403
    assert sharing.share(draft_id, preview, preview_token="!" * 64).status_code == 403
    assert sharing.share(draft_id, preview, expected_version=2).status_code == 409
    assert sharing.share(draft_id, preview, fields=["goal"]).status_code == 409
    assert sharing.share(draft_id, preview, project_id=str(sharing.other_project_id)).status_code == 409
    assert sharing.share(draft_id, preview).status_code == 303

    # The successful command refers to the stored share's version, even if the draft has since advanced.
    with sharing.transaction() as tx:
        tx.execute("UPDATE private_drafts SET version = 2 WHERE id = %s", (draft_id,))
    assert sharing.share(draft_id, preview).status_code == 303
    assert sharing.snapshot() == old_copy
    with sharing.transaction() as tx:
        receipts = tx.execute("SELECT * FROM command_receipts WHERE action = 'share.publish'").fetchall()
        assert receipts == [legacy]
        tx.execute("UPDATE project_shares SET source_version = 2 WHERE id = %s", (old_copy["id"],))
    assert sharing.share(draft_id, preview).status_code in (403, 404, 409)
    with sharing.transaction() as tx:
        tx.execute("UPDATE project_shares SET source_version = 1 WHERE id = %s", (old_copy["id"],))
        tx.execute("UPDATE project_shares SET fields = fields - 'checks' WHERE id = %s", (old_copy["id"],))
    assert sharing.share(draft_id, preview).status_code in (403, 404, 409)
    with sharing.transaction() as tx:
        tx.execute("UPDATE project_shares SET fields = jsonb_set(fields, '{checks}', to_jsonb(%s::text)) WHERE id = %s",
                   (old_copy["fields"]["checks"], old_copy["id"]))
        tx.execute("UPDATE command_receipts SET authority = jsonb_set(authority, '{project_id}', to_jsonb(%s::text))"
                   " WHERE command_id = %s", (str(sharing.other_project_id), command_id))
    assert sharing.share(draft_id, preview).status_code in (403, 404, 409)
    with sharing.transaction() as tx:
        tx.execute("UPDATE command_receipts SET authority = jsonb_set(authority, '{project_id}', to_jsonb(%s::text))"
                   " WHERE command_id = %s", (str(sharing.project_id), command_id))
    membership = sharing.leave_project()
    assert sharing.share(draft_id, preview).status_code == 404
    sharing.rejoin_project(membership)
    if has_membership:
        assert sharing.share(draft_id, preview).status_code in (403, 404, 409)
    else:
        assert sharing.share(draft_id, preview).status_code == 303
    assert sharing.snapshot() == old_copy


def test_legacy_explicit_deny_retry_preserves_command_digest(sharing):
    from worklore.identity.commands import Command
    from worklore.identity.session import SESSION_COOKIE, find_session

    draft_id = sharing.create("lin")
    assistant = sharing.assistant()
    command_id = uuid4()
    fields = ["goal", "checks"]
    assert sharing.grant(draft_id, fields=fields[::-1], decision="deny", command_id=command_id).status_code == 303
    with sharing.transaction() as tx:
        session = find_session(tx, sharing.identity.clients["lin"].cookies.get(SESSION_COOKIE))
        legacy_command = Command.prepare(session.actor, command_id, "grant.create", [
            draft_id, sharing.project_id, assistant.id, 1, fields, 30, 2, "deny",
        ])
        receipt = tx.execute("UPDATE command_receipts SET input_digest = %s WHERE command_id = %s RETURNING *",
                             (legacy_command.digest, command_id)).fetchone()
        tx.execute("UPDATE private_grants SET fields = %s WHERE id = %s", (fields, receipt["result_id"]))

    assert sharing.grant(draft_id, fields=fields, decision="deny", command_id=command_id).status_code == 303
    assert sharing.grant(draft_id, fields=["checks"], decision="deny", command_id=command_id).status_code == 409
    assert sharing.grant(draft_id, fields=[], decision="deny", command_id=command_id).status_code == 409
    with sharing.transaction() as tx:
        assert tx.execute("SELECT * FROM command_receipts WHERE command_id = %s", (command_id,)).fetchone() == receipt
        assert tx.execute("SELECT id, fields FROM private_grants").fetchall() == [
            {"id": receipt["result_id"], "fields": fields},
        ]


def test_pre_migration_delegated_read_retries_without_spending_another_call(sharing):
    draft = sharing.create("lin")
    assert sharing.grant(draft, call_limit=1).status_code == 303
    command = {"command_id": uuid4(), "expected_version": 1}
    first = sharing.read_delegated(draft, **command)
    with sharing.transaction() as tx:
        tx.execute(
            """UPDATE command_receipts SET authority = (authority - 'roles') || '{"role":"owner"}'::jsonb
               WHERE command_id = %s""", (command["command_id"],),
        )
    assert sharing.read_delegated(draft, **command) == first
    with sharing.transaction() as tx:
        assert tx.execute("SELECT used_calls FROM private_grants").fetchone()["used_calls"] == 1


def test_preview_expires_when_membership_is_replaced(sharing):
    draft_id = sharing.create("lin")
    preview = sharing.preview(draft_id)

    former_membership = sharing.leave_project()
    assert sharing.share(draft_id, preview).status_code == 404
    sharing.rejoin_project(former_membership)

    assert sharing.share(draft_id, preview).status_code in (403, 409)
    assert sharing.snapshot() is None
    assert sharing.share(draft_id, sharing.preview(draft_id)).status_code == 303


@pytest.mark.parametrize("new_version", [1, 2])
def test_preview_expires_when_selected_draft_content_changes(sharing, new_version):
    draft_id = sharing.create("lin")
    preview = sharing.preview(draft_id)
    with sharing.transaction() as tx:
        tx.execute("UPDATE private_drafts SET goal = %s, version = %s WHERE id = %s",
                   ("改变后的目标", new_version, draft_id))
    assert sharing.share(draft_id, preview, expected_version=new_version).status_code in (403, 409)
    assert sharing.share(draft_id, preview).status_code in (403, 409)
    assert sharing.snapshot() is None


def test_revocation_blocks_new_reads_preserves_shared_copy(sharing):
    draft_id = sharing.create("lin")
    assert sharing.grant(draft_id, fields=["goal"]).status_code == 303
    prior_grant = sharing.latest_grant()
    assert sharing.grant(draft_id, fields=["checks"]).status_code == 303
    current_grant = sharing.latest_grant()
    assert sharing.read_delegated(draft_id) == (current_grant, {"checks": "空结果有提示"})
    assert sharing.share(draft_id, sharing.preview(draft_id)).status_code == 303
    old_copy = sharing.snapshot()

    command_id = str(uuid4())
    assert sharing.revoke(current_grant, command_id=command_id, csrf_token="wrong").status_code == 403
    assert sharing.revoke(current_grant, command_id=command_id).status_code == 303
    assert sharing.revoke(current_grant, command_id=command_id).status_code == 303
    assert sharing.revoke(current_grant, command_id=command_id, expected_version=2).status_code == 409
    with pytest.raises(HTTPException) as denied:
        sharing.read_delegated(draft_id)
    assert denied.value.status_code == 403

    after_revoke = sharing.snapshot()
    assert old_copy == after_revoke
    assert str(after_revoke["source_draft_id"]) == draft_id
    assert PRIVATE_NOTE not in str(after_revoke)
    with sharing.transaction() as tx:
        grants = tx.execute("SELECT id, revoked_at FROM private_grants").fetchall()
        assert {row["id"] for row in grants if row["revoked_at"]} == {prior_grant, current_grant}


def test_private_commands_bind_receipts_and_audit_denials_without_content(sharing):
    command_id = str(uuid4())
    draft = {"goal": "验收", "private_note": PRIVATE_NOTE, "command_id": command_id}
    assert sharing.post("lin", "/drafts", **(draft | {"csrf_token": "wrong"})).status_code == 403
    first = sharing.post("lin", "/drafts", **draft)
    assert first.status_code == 303
    assert sharing.post("lin", "/drafts", **draft).headers["location"] == first.headers["location"]
    assert sharing.post("lin", "/drafts", **(draft | {"goal": "修改后的值"})).status_code == 409
    assert sharing.post("chen", "/drafts", **draft).status_code == 409
    draft_id = first.headers["location"].split("draft_id=")[1]

    grant_id = str(uuid4())
    assert sharing.grant(draft_id, command_id=grant_id, csrf_token="wrong").status_code == 403
    assert sharing.grant(draft_id, command_id=grant_id).status_code == 303
    assert sharing.grant(draft_id, command_id=grant_id).status_code == 303
    assert sharing.grant(draft_id, command_id=grant_id, fields=["checks"]).status_code == 409
    assert sharing.grant(draft_id, assistant=sharing.assistant("chen-assistant")).status_code == 404
    actual_grant_id = sharing.latest_grant()
    assert sharing.post("chen", f"/grants/{actual_grant_id}/revoke").status_code == 404

    with sharing.transaction() as tx:
        receipts = tx.execute("SELECT * FROM command_receipts ORDER BY action").fetchall()
        denials = tx.execute("SELECT * FROM private_denials ORDER BY action").fetchall()
        assert tx.execute("SELECT count(*) AS total FROM private_grants").fetchone()["total"] == 1
    assert [row["action"] for row in receipts] == ["draft.create", "grant.create"]
    assert all(len(row["input_digest"]) == 64 and row["result_version"] == 1 and row["authority"] for row in receipts)
    assert {row["reason"] for row in denials} >= {"recipient_unavailable", "grant_unavailable"}
    assert PRIVATE_NOTE not in str(receipts + denials)


@pytest.mark.parametrize("condition", [
    "expired", "revoked", "left", "denied", "disabled", "project_limit", "suspended", "account_disabled",
])
def test_delegation_requires_current_authority(sharing, condition):
    draft_id = sharing.create("lin")
    assert sharing.grant(draft_id, fields=["goal", "checks"]).status_code == 303
    grant_id = sharing.latest_grant()
    assert sharing.read_delegated(draft_id) == (grant_id, {"goal": "增加筛选", "checks": "空结果有提示"})
    if condition == "expired":
        with sharing.transaction() as tx:
            tx.execute("UPDATE private_grants SET expires_at = created_at + %s WHERE id = %s",
                       (timedelta(microseconds=1), grant_id))
    elif condition == "revoked":
        assert sharing.share(draft_id, sharing.preview(draft_id)).status_code == 303
        assert sharing.revoke(grant_id).status_code == 303
        with sharing.transaction() as tx:
            assert str(tx.execute("SELECT source_draft_id FROM project_shares").fetchone()["source_draft_id"]) == draft_id
    elif condition == "left":
        preview = sharing.preview(draft_id)
        former_member = sharing.leave_project()
        assert sharing.share(draft_id, preview).status_code == 404
        sharing.rejoin_project(former_member)
    elif condition == "denied":
        assert sharing.grant(draft_id, decision="deny").status_code == 303
    elif condition == "disabled":
        with sharing.transaction() as tx:
            tx.execute("UPDATE actors SET enabled = false WHERE slug = 'lin-assistant'")
    elif condition == "project_limit":
        with sharing.transaction() as tx:
            tx.execute("UPDATE projects SET tool_call_limit = 1 WHERE id = %s", (sharing.project_id,))
    elif condition == "suspended":
        with sharing.transaction() as tx:
            tx.execute("UPDATE org_memberships SET status = 'suspended' WHERE role = 'owner'")
    elif condition == "account_disabled":
        with sharing.transaction() as tx:
            tx.execute("UPDATE accounts SET enabled = false WHERE login_key = 'lin'")
    with pytest.raises(HTTPException) as denied:
        sharing.read_delegated(draft_id)
    assert denied.value.status_code in (403, 404)


def test_preview_is_bound_to_org_membership_version(sharing):
    draft = sharing.create("lin")
    preview = sharing.preview(draft)
    with sharing.transaction() as tx:
        tx.execute("UPDATE org_memberships SET version = version + 1 WHERE role = 'owner'")
    assert sharing.share(draft, preview).status_code in (403, 409)
    assert sharing.snapshot() is None
    assert sharing.share(draft, sharing.preview(draft)).status_code == 303


def test_delegation_is_bound_to_owner_project_fields_and_quota(sharing):
    from worklore.briefs.sharing import publish

    draft_id = sharing.create("lin")
    assert sharing.grant(draft_id, assistant=sharing.assistant("chen-assistant")).status_code == 404
    assert sharing.grant(draft_id, fields=["private_note"]).status_code == 422
    assert sharing.grant(draft_id, call_limit=1).status_code == 303
    for scope in ({"assistant": sharing.assistant("chen-assistant")}, {"project_id": sharing.other_project_id}):
        with pytest.raises(HTTPException):
            sharing.read_delegated(draft_id, **scope)
    assert sharing.read_delegated(draft_id)[1] == {"goal": "增加筛选"}
    assistant = sharing.assistant()
    with pytest.raises(HTTPException) as unauthorized, sharing.transaction() as tx:
        publish(tx, assistant, draft_id, ["goal"], sharing.project_id)
    assert unauthorized.value.status_code == 404
    assert sharing.snapshot() is None
    with pytest.raises(HTTPException) as denied:
        sharing.read_delegated(draft_id)
    assert denied.value.status_code == 403


def test_deny_entire_draft_without_selecting_fields(sharing):
    draft_id = sharing.create("lin")
    assert sharing.grant(draft_id, fields=[]).status_code == 422
    assert sharing.grant(draft_id, fields=["goal", "checks"]).status_code == 303
    command = {"command_id": uuid4(), "expected_version": 1}
    assert sharing.read_delegated(draft_id)[1] == {"goal": "增加筛选", "checks": "空结果有提示"}
    assert sharing.grant(draft_id, fields=[], decision="deny").status_code == 303
    with pytest.raises(HTTPException) as denied:
        sharing.read_delegated(draft_id, **command)
    assert denied.value.status_code == 403
    assert denied.value.reason == "explicit_denial"


@pytest.mark.parametrize("revocation", ["revoked", "expired", "denied", "replaced", "left", "fields_changed", "content_changed"])
def test_delegated_read_retry_consumes_quota_once_and_rechecks_authority(sharing, revocation):
    from worklore.identity.policy import DRAFT_READ, authorize

    draft_id = sharing.create("lin")
    assert sharing.grant(draft_id, fields=["goal"], call_limit=1).status_code == 303
    grant_id = sharing.latest_grant()
    command = {"command_id": uuid4(), "expected_version": 1}

    assistant = sharing.assistant()
    with sharing.transaction() as tx:
        assert authorize(tx, assistant, DRAFT_READ, draft_id, sharing.project_id, **command) == grant_id
    assert sharing.read_delegated(draft_id, **command) == (grant_id, {"goal": "增加筛选"})
    with pytest.raises(HTTPException) as conflict:
        sharing.read_delegated(draft_id, **(command | {"expected_version": 2}))
    assert conflict.value.status_code == 409
    with sharing.transaction() as tx:
        assert tx.execute("SELECT used_calls FROM private_grants").fetchone()["used_calls"] == 1
        receipts = tx.execute("SELECT * FROM command_receipts WHERE action = %s", (DRAFT_READ,)).fetchall()
    assert len(receipts) == 1
    assert receipts[0]["command_id"] == command["command_id"]
    assert receipts[0]["result_id"] == grant_id
    assert receipts[0]["authority"]["fields"] == ["goal"]
    assert PRIVATE_NOTE not in str(receipts)

    if revocation == "revoked":
        assert sharing.revoke(grant_id).status_code == 303
    elif revocation == "expired":
        with sharing.transaction() as tx:
            tx.execute("UPDATE private_grants SET expires_at = created_at + INTERVAL '1 microsecond' WHERE id = %s",
                       (grant_id,))
    elif revocation == "denied":
        assert sharing.grant(draft_id, fields=[], decision="deny").status_code == 303
    elif revocation == "replaced":
        assert sharing.grant(draft_id, fields=["goal"]).status_code == 303
    elif revocation == "left":
        sharing.rejoin_project(sharing.leave_project())
    elif revocation == "fields_changed":
        with sharing.transaction() as tx:
            tx.execute("UPDATE private_grants SET fields = ARRAY['checks'] WHERE id = %s", (grant_id,))
    elif revocation == "content_changed":
        with sharing.transaction() as tx:
            tx.execute("UPDATE private_drafts SET goal = '后续版本正文' WHERE id = %s", (draft_id,))
    with pytest.raises(HTTPException) as denied:
        sharing.read_delegated(draft_id, **command)
    assert denied.value.status_code in (403, 409)


@pytest.mark.parametrize("blocking_row", ["account", "membership"])
@pytest.mark.parametrize("delegated", [False, True], ids=["owned", "delegated"])
def test_draft_read_waits_for_profile_before_locking_owner(sharing, delegated, blocking_row):
    from worklore.identity.policy import owned_draft, read_delegated_fields
    from worklore.identity.session import Actor

    draft = UUID(sharing.create("lin"))
    assistant = sharing.assistant()
    owner = Actor(assistant.owner_id, assistant.org_id, "human", None)
    if delegated:
        assert sharing.grant(draft).status_code == 303

    def read(tx):
        if delegated:
            return read_delegated_fields(tx, assistant, draft, sharing.project_id)[1]["goal"]
        return owned_draft(tx, owner, draft)["goal"]

    with sharing.transaction() as reader, ThreadPoolExecutor(max_workers=1) as pool:
        reader_pid = reader.info.backend_pid
        with sharing.transaction() as profile:
            if blocking_row == "account":
                profile.execute("SELECT id FROM accounts WHERE login_key = 'lin' FOR UPDATE")
            else:
                profile.execute("SELECT id FROM org_memberships WHERE actor_id = %s FOR UPDATE", (owner.id,))
            result = pool.submit(read, reader)
            deadline = monotonic() + 5
            while not profile.execute(
                "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s)) AS waiting", (reader_pid,),
            ).fetchone()["waiting"]:
                if result.done():
                    result.result()
                    pytest.fail(f"Read did not wait for the {blocking_row}")
                assert monotonic() < deadline, f"Reader did not reach the {blocking_row} lock"
                sleep(0.01)

            # A conflicting owner lock here would complete the deadlock cycle.
            profile.execute("SELECT id FROM actors WHERE id = %s FOR NO KEY UPDATE NOWAIT", (owner.id,))
            if blocking_row == "account":
                profile.execute("UPDATE accounts SET display_name = '新名字' WHERE login_key = 'lin'")
                profile.execute("UPDATE actors SET display_name = '新名字' WHERE id = %s", (owner.id,))
        assert result.result(timeout=5) == "增加筛选"


@pytest.mark.parametrize("retry_same_command", [False, True])
def test_concurrent_delegation_cannot_overspend_one_call(sharing, retry_same_command):
    draft_id = sharing.create("lin")
    assert sharing.grant(draft_id, call_limit=1).status_code == 303
    assistant = sharing.assistant()
    start = Barrier(2, timeout=5)
    command = {"command_id": uuid4(), "expected_version": 1} if retry_same_command else {}

    def request_call():
        start.wait()
        try:
            sharing.read_delegated(draft_id, assistant=assistant, **command)
        except HTTPException as exc:
            return exc.status_code
        return 200

    with ThreadPoolExecutor(max_workers=2) as calls:
        expected = [200, 200] if retry_same_command else [200, 403]
        assert sorted(calls.map(lambda _: request_call(), range(2))) == expected
    with sharing.transaction() as tx:
        assert tx.execute("SELECT used_calls FROM private_grants").fetchone()["used_calls"] == 1


def test_grant_history_matches_effective_authority(sharing):
    draft = sharing.create("lin")
    assert sharing.grant(draft, call_limit=1).status_code == 303
    assert sharing.grant(draft, fields=["checks"], decision="deny").status_code == 303
    denied = sharing.latest_grant()
    history = sharing.private("lin", draft_id=draft).text
    assert "解除拒绝" in history and "整份草稿" in history
    assert "被拒绝规则阻止" in history and "可能恢复" in history
    assert sharing.revoke(denied).status_code == 303
    assert sharing.read_delegated(draft)[1] == {"goal": "增加筛选"}
    assert "次数已用完" in sharing.private("lin", draft_id=draft).text


def test_identify_same_name_destinations(sharing):
    draft = sharing.create("lin")
    with sharing.transaction() as tx:
        tx.execute("UPDATE projects SET name = '同名项目'")
        tx.execute(
            """INSERT INTO actors (org_id, kind, slug, display_name, owner_id)
               SELECT org_id, kind, 'other-helper', display_name, owner_id
               FROM actors WHERE slug = 'lin-assistant'"""
        )
    assert sharing.grant(draft).status_code == 303
    preview = sharing.preview(draft)
    assert "product-pilot" in preview.text.split('id="share-preview"', 1)[1].split("</section>", 1)[0]
    for slug in ("product-pilot", "other", "lin-assistant", "other-helper"):
        assert f"@{slug}" in preview.text
    assert sharing.share(draft, preview).status_code == 303
    assert "@product-pilot" in sharing.private("chen").text
