import json
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from hmac import compare_digest, digest
from re import fullmatch
from secrets import token_bytes
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from psycopg.types.json import Jsonb

from worklore.agents.personal import check_generated_share, generated_scope
from worklore.db import Tx
from worklore.identity.commands import Command, expect_version
from worklore.identity.policy import (
    CAPABILITY_ROLES,
    DRAFT_READ,
    PERSONAL_MODEL,
    PREPARE_BRIEF,
    SHAREABLE,
    PolicyDenied,
    effective_allowance,
    lock_sharing_scope,
    owned_draft,
    project_scope,
    record_denial,
    selected_fields,
)
from worklore.identity.session import (
    SESSION_COOKIE,
    Actor,
    Session,
    check_org_write,
    find_session,
)
from worklore.ui.context import build_shell
from worklore.ui.render import render

_PREVIEW_KEY = token_bytes(32)


@dataclass(frozen=True)
class PublicationProof:
    session_token: str | None
    command_id: UUID
    expected_version: int
    preview_token: str


def publish(tx: Tx, owner: Actor, draft_id: UUID, fields: list[str], project_id: UUID, *,
            proof: PublicationProof | None = None) -> UUID:
    if proof is None:
        owned_draft(tx, owner, draft_id)
        raise PolicyDenied("preview_required")
    lock_sharing_scope(tx, owner.org_id)
    session = find_session(tx, proof.session_token, lock=True)
    if session is None or session.actor != owner:
        raise PolicyDenied("preview_required")
    return _publish_locked(tx, session, draft_id, fields, project_id, proof)


def _publish_locked(tx: Tx, session: Session, draft_id: UUID, fields: list[str], project_id: UUID,
                    proof: PublicationProof) -> UUID:
    """Both entry points have locked the organization before validating the session."""
    owner = session.actor
    draft = owned_draft(tx, owner, draft_id)
    selection = selected_fields(fields)
    command = Command.prepare(owner, proof.command_id, "share.publish",
                              [draft_id, project_id, proof.expected_version, selection])
    project = project_scope(tx, owner.org_id, owner.id, project_id, "share")
    receipt = command.receipt(tx)
    if not fullmatch(r"[0-9a-f]{64}", proof.preview_token):
        raise PolicyDenied("preview_required")
    preview_digest = sha256(f"{session.csrf_token}/{proof.preview_token}".encode("ascii")).hexdigest()
    if receipt:
        authority = receipt["authority"]
        # A pre-migration receipt may contain just one historical role.
        roles = authority.get("roles", [authority.get("role")])
        if (authority.get("project_id") != str(project_id) or roles != project["roles"]
                or ("membership_id" in authority and authority["membership_id"] != str(project["membership_id"]))):
            raise PolicyDenied("share_unavailable", missing=True)
        if "preview_digest" in authority:
            if not compare_digest(preview_digest, authority["preview_digest"]):
                raise PolicyDenied("preview_required")
        else:
            # Legacy receipts predate the stored proof digest. Only the existing copy can be returned.
            stored_share = tx.execute(
                """SELECT id FROM project_shares WHERE id = %s AND org_id = %s AND project_id = %s
                   AND owner_id = %s AND source_draft_id = %s AND source_version = %s
                   AND fields ?& %s::text[] AND fields - %s::text[] = '{}'::jsonb FOR SHARE""",
                (receipt["result_id"], owner.org_id, project_id, owner.id, draft_id, proof.expected_version,
                 selection, selection),
            ).fetchone()
            if stored_share is None:
                raise PolicyDenied("share_unavailable", missing=True)
        return receipt["result_id"]

    expect_version(draft["version"], proof.expected_version)
    check_generated_share(generated_scope(tx, owner, draft_id), project_id, selection)
    values = {field: draft[field] for field in selection}
    if not compare_digest(proof.preview_token, _preview_signature(session, command, project, values)):
        raise PolicyDenied("preview_required")
    share = tx.execute(
        """INSERT INTO project_shares (org_id, project_id, owner_id, source_draft_id, source_version, fields)
           VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
        (owner.org_id, project_id, owner.id, draft_id, draft["version"], Jsonb(values)),
    ).fetchone()
    return command.record(tx, share["id"], 1, {
        "roles": project["roles"], "project_id": str(project_id), "project_version": project["version"],
        "actor_version": session.actor_version, "membership_id": str(project["membership_id"]),
        "org_membership_version": session.membership_version,
        "preview_digest": preview_digest,
    })


@contextmanager
def _access(tx: Tx, actor: Actor, action: str, resource_id: UUID | None = None,
            project_id: UUID | None = None):
    try:
        with tx.transaction():
            yield
    except PolicyDenied as exc:
        record_denial(tx, actor, action, exc.reason, resource_id, project_id)
        tx.commit()
        raise


def _draft_page(draft_id: UUID) -> RedirectResponse:
    return RedirectResponse(f"/private?draft_id={draft_id}", 303)


def _preview_signature(session: Session, command: Command, project, values: dict[str, str]) -> str:
    # Rejoining creates a fresh membership identity, even when the role matches.
    message = json.dumps([
        session.csrf_token, str(command.actor.org_id), str(command.actor.id), session.actor_version,
        session.context_version, session.membership_version,
        str(command.id), command.digest, str(project["membership_id"]), project["roles"],
        project["version"], project["name"], project["slug"], values,
    ], sort_keys=True, separators=(",", ":")).encode()
    return digest(_PREVIEW_KEY, message, "sha256").hex()


def _private_context(tx: Tx, actor: Actor) -> dict:
    params = (actor.org_id, actor.id)
    drafts = tx.execute(
        """SELECT id, goal FROM private_drafts WHERE org_id = %s AND owner_id = %s
           ORDER BY created_at DESC, id""", params,
    ).fetchall()
    projects = tx.execute(
        """SELECT p.id, p.name, p.slug FROM projects p
           WHERE p.org_id = %s AND NOT p.frozen AND EXISTS (
               SELECT 1 FROM project_role_assignments r WHERE r.project_id = p.id AND r.org_id = p.org_id
               AND r.actor_id = %s AND r.role = ANY(%s::text[])
           ) ORDER BY p.name, p.id""", (*params, list(CAPABILITY_ROLES["share"])),
    ).fetchall()
    assistants = tx.execute(
        """SELECT id, display_name, slug FROM actors WHERE org_id = %s AND owner_id = %s
             AND kind = 'personal' AND enabled ORDER BY is_default_assistant DESC, display_name, id""", params,
    ).fetchall()
    shares = tx.execute(
        """SELECT s.id, s.fields, s.created_at, p.name, p.slug AS project_slug, a.display_name FROM project_shares AS s
           JOIN projects AS p ON p.id = s.project_id AND p.org_id = s.org_id
           LEFT JOIN actors AS a ON a.id = s.owner_id AND a.org_id = s.org_id
           WHERE s.org_id = %s AND EXISTS (
               SELECT 1 FROM project_role_assignments r WHERE r.project_id = s.project_id AND r.org_id = s.org_id
               AND r.actor_id = %s AND r.role = ANY(%s::text[])
           ) ORDER BY s.created_at DESC, s.id""", (*params, list(CAPABILITY_ROLES["view"])),
    ).fetchall()
    return {"drafts": drafts, "projects": projects, "assistants": assistants, "shares": shares}


def _grant_history(tx: Tx, draft_id: UUID) -> list[dict]:
    grants = tx.execute(
        """SELECT g.*, a.display_name, a.slug AS assistant_slug, a.enabled, p.frozen,
                  latest.draft_id AS generated_id, latest.status, latest.reason, latest.usage, latest.simulated,
                  t.id AS task_id,t.version AS task_version,t.state AS task_state,t.tools_used,
                  coalesce(p.tool_call_limit, 0) AS tool_call_limit,
                  coalesce(p.name, '已离开的项目') AS project_name, coalesce(p.slug, '—') AS project_slug,
                  g.expires_at <= statement_timestamp() AS expired,
                  g.revoked_at IS NULL AND g.expires_at > statement_timestamp() AS active
           FROM private_grants AS g LEFT JOIN projects AS p ON p.id = g.project_id AND p.org_id = g.org_id
             AND EXISTS (SELECT 1 FROM project_role_assignments r WHERE r.project_id = g.project_id
                         AND r.org_id = g.org_id AND r.actor_id = g.owner_id)
           JOIN actors AS a ON a.id = g.assistant_id
           LEFT JOIN tasks t ON t.kind='personal' AND t.resource_id=g.draft_id AND t.org_id=g.org_id
                           AND t.project_id=p.id AND t.responsible_id=g.owner_id
           LEFT JOIN LATERAL (
             SELECT r.draft_id, c.status, c.reason, c.usage, c.simulated
             FROM personal_runs r JOIN model_calls c ON c.id=r.call_log_id AND c.org_id=r.org_id
             WHERE r.grant_id=g.id AND r.org_id=g.org_id AND r.owner_id=g.owner_id
             ORDER BY r.started_at DESC LIMIT 1
           ) latest ON true WHERE g.draft_id = %s
           ORDER BY g.created_at DESC, g.id""", (draft_id,),
    ).fetchall()
    by_scope = defaultdict(list)
    for row in grants:
        by_scope[row["assistant_id"], row["project_id"]].append(row)
    labels = {
        "explicit_denial": "被拒绝规则阻止",
        "project_budget_exhausted": "项目额度已用完",
        "grant_budget_exhausted": "次数已用完",
        "grant_unavailable": "已被替代",
    }
    for scope in by_scope.values():
        try:
            current = effective_allowance(scope, scope[0]["tool_call_limit"])
            reason = None
        except PolicyDenied as exc:
            current, reason = None, labels[exc.reason]
        for row in scope:
            row["blocked_reason"] = None if row is current else reason or "已被替代"
            if not row["enabled"]:
                row["blocked_reason"] = "助理已停用"
            elif row["frozen"]:
                row["blocked_reason"] = "项目已冻结"
    return grants


Version = Annotated[int, Form(ge=1)]
CommandID = Annotated[UUID, Form()]
Fields = Annotated[list[str], Form()]
Csrf = Annotated[str | None, Form()]


def register_sharing(app: FastAPI, templates: Jinja2Templates) -> None:
    @app.get("/private")
    def private_page(request: Request, draft_id: UUID | None = None, project_id: UUID | None = None,
                     fields: Annotated[list[str] | None, Query()] = None):
        with app.state.transaction() as tx:
            session = find_session(tx, request.cookies.get(SESSION_COOKIE), lock=True)
            if session is None:
                return RedirectResponse("/", 303)
            actor = session.actor
            context = _private_context(tx, actor)
            draft = preview = generated = None
            grants = []
            if draft_id is not None:
                with _access(tx, actor, DRAFT_READ, draft_id, project_id):
                    draft = owned_draft(tx, actor, draft_id)
                    generated = generated_scope(tx, actor, draft_id)
                grants = _grant_history(tx, draft_id)
                if project_id is not None:
                    with _access(tx, actor, "share.preview", draft_id, project_id):
                        project = project_scope(tx, actor.org_id, actor.id, project_id, "share")
                        selection = selected_fields(fields or [])
                        check_generated_share(generated, project_id, selection)
                    command = Command.prepare(actor, uuid4(), "share.publish",
                                              [draft_id, project_id, draft["version"], selection])
                    values = {field: draft[field] for field in selection}
                    preview = {
                        "project_id": project_id, "project_name": project["name"], "project_slug": project["slug"],
                        "values": values, "command_id": command.id,
                        "token": _preview_signature(session, command, project, values),
                    }
            shell = build_shell(tx, request, session, current="private")
        return render(request, templates, "private.html", context | {
            "shell": shell, "session": session, "draft": draft, "preview": preview, "grants": grants,
            "labels": SHAREABLE, "uuid4": uuid4, "generated": generated,
        })

    @app.post("/drafts")
    def create_draft(request: Request, command_id: CommandID, expected_version: Version,
                     goal: Annotated[str, Form(min_length=1, max_length=4000)],
                     checks: Annotated[str, Form(max_length=4000)] = "",
                     technical_agreement: Annotated[str, Form(max_length=4000)] = "",
                     private_note: Annotated[str, Form(max_length=4000)] = "", csrf_token: Csrf = None):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, csrf_token)
            if not goal.strip():
                raise HTTPException(422, "请填写草稿目标")
            actor = session.actor
            values = [goal, checks, technical_agreement, private_note]
            command = Command.prepare(actor, command_id, "draft.create", [expected_version, values])
            result_id = command.replay(tx)
            if result_id is None:
                expect_version(1, expected_version)
                row = tx.execute(
                    """INSERT INTO private_drafts (org_id, owner_id, goal, checks, technical_agreement, private_note)
                       VALUES (%s, %s, %s, %s, %s, %s) RETURNING id, version""",
                    (actor.org_id, actor.id, *values),
                ).fetchone()
                result_id = command.record(tx, row["id"], row["version"], {
                    "role": "draft_owner", "actor_version": session.actor_version,
                })
        return _draft_page(result_id)

    @app.post("/grants")
    def create_grant(request: Request, command_id: CommandID, expected_version: Version,
                     draft_id: Annotated[UUID, Form()], project_id: Annotated[UUID, Form()],
                     assistant_id: Annotated[UUID, Form()],
                     minutes: Annotated[int, Form(ge=1, le=1440)],
                     call_limit: Annotated[int, Form(ge=1, le=20)],
                     fields: Annotated[list[str] | None, Form()] = None,
                     decision: Annotated[Literal["allow", "deny"], Form()] = "allow", csrf_token: Csrf = None):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, csrf_token)
            actor = session.actor
            with _access(tx, actor, "grant.create", draft_id, project_id):
                draft = owned_draft(tx, actor, draft_id, exclusive=True)
                if generated_scope(tx, actor, draft_id):
                    raise PolicyDenied("preview_not_source")
                selection = list(SHAREABLE) if decision == "deny" and not fields else selected_fields(fields or [])
                command = Command.prepare(actor, command_id, "grant.create", [
                    draft_id, project_id, assistant_id, expected_version, selection, minutes, call_limit, decision,
                ])
                project = project_scope(tx, actor.org_id, actor.id, project_id, "share")
                assistant = tx.execute(
                    """SELECT id, version FROM actors WHERE id = %s AND org_id = %s AND owner_id = %s
                         AND kind = 'personal' AND enabled FOR SHARE""",
                    (assistant_id, actor.org_id, actor.id),
                ).fetchone()
                if assistant is None:
                    raise PolicyDenied("recipient_unavailable", missing=True)
                receipt = command.receipt(tx)
                if receipt is not None:
                    if not tx.execute(
                        """SELECT 1 FROM private_grants WHERE id = %s AND version = %s
                           AND revoked_at IS NULL AND expires_at > clock_timestamp() FOR SHARE""",
                        (receipt["result_id"], receipt["result_version"]),
                    ).fetchone():
                        raise PolicyDenied("grant_unavailable")
                else:
                    expect_version(draft["version"], expected_version)
                    if decision == "allow" and call_limit > project["tool_call_limit"]:
                        raise PolicyDenied("project_budget_exceeded")
                    if decision == "allow":
                        tx.execute(
                            """UPDATE private_grants SET revoked_at = clock_timestamp(), version = version + 1
                               WHERE draft_id = %s AND assistant_id = %s AND project_id = %s
                                 AND org_id = %s AND owner_id = %s AND decision = 'allow' AND revoked_at IS NULL""",
                            (draft_id, assistant_id, project_id, actor.org_id, actor.id),
                        )
                    row = tx.execute(
                        """INSERT INTO private_grants
                             (org_id, owner_id, draft_id, assistant_id, project_id, action, purpose, tool, fields,
                              decision, call_limit, created_at, expires_at)
                           SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, issued, issued + %s
                           FROM (SELECT clock_timestamp() AS issued) AS time RETURNING id, version""",
                        (actor.org_id, actor.id, draft_id, assistant_id, project_id, DRAFT_READ, PREPARE_BRIEF,
                         PERSONAL_MODEL, selection, decision, call_limit, timedelta(minutes=minutes)),
                    ).fetchone()
                    command.record(tx, row["id"], row["version"], {
                        "roles": project["roles"], "project_id": str(project_id), "project_version": project["version"],
                        "actor_version": session.actor_version, "membership_id": str(project["membership_id"]),
                        "org_membership_version": session.membership_version,
                        "recipient_version": assistant["version"],
                    })
        return _draft_page(draft_id)

    @app.post("/shares")
    def create_share(request: Request, command_id: CommandID, expected_version: Version,
                     draft_id: Annotated[UUID, Form()], project_id: Annotated[UUID, Form()], fields: Fields,
                     preview_token: Annotated[str, Form(max_length=64)], csrf_token: Csrf = None):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, csrf_token)
            actor = session.actor
            with _access(tx, actor, "share.publish", draft_id, project_id):
                proof = PublicationProof(request.cookies.get(SESSION_COOKIE), command_id, expected_version, preview_token)
                _publish_locked(tx, session, draft_id, fields, project_id, proof)
        return _draft_page(draft_id)

    @app.post("/grants/{grant_id}/revoke")
    def revoke_grant(request: Request, grant_id: UUID, command_id: CommandID, expected_version: Version,
                     csrf_token: Csrf = None):
        with app.state.transaction() as tx:
            session = check_org_write(tx, request, csrf_token)
            actor = session.actor
            with _access(tx, actor, "grant.revoke", grant_id):
                command = Command.prepare(actor, command_id, "grant.revoke", [grant_id, expected_version])
                replay = command.replay(tx)
                grant = tx.execute(
                    """SELECT draft_id, version, revoked_at FROM private_grants
                       WHERE id = %s AND org_id = %s AND owner_id = %s FOR UPDATE""",
                    (grant_id, actor.org_id, actor.id),
                ).fetchone()
                if grant is None:
                    raise PolicyDenied("grant_unavailable", missing=True)
                if replay is None:
                    expect_version(grant["version"], expected_version)
                    version = grant["version"]
                    if grant["revoked_at"] is None:
                        version += 1
                        tx.execute("UPDATE private_grants SET revoked_at = clock_timestamp(), version = %s WHERE id = %s",
                                   (version, grant_id))
                    from worklore.tasks.control import invalidate_access
                    invalidate_access(tx, actor.org_id)
                    command.record(tx, grant_id, version, {"role": "draft_owner", "actor_version": session.actor_version})
        return _draft_page(grant["draft_id"])
