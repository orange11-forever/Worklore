from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID, uuid4

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from worklore.agents.ports import (
    ModelCall,
    ModelError,
    ModelPort,
    ModelResult,
    log_call,
)
from worklore.agents.runtime import fail, preparation, reserve_call
from worklore.db import Tx, transaction
from worklore.identity.accounts import Actor
from worklore.identity.policy import PolicyDenied, read_delegated_fields, record_denial
from worklore.identity.session import check_org_write, lock_organization
from worklore.tasks.handoff import Lease, complete


@dataclass(frozen=True)
class DraftPreview:
    status: str
    draft_id: UUID | None
    fields: tuple[str, ...]
    call_log_id: UUID | None
    reason: str | None = None


@dataclass(frozen=True)
class _Delegation:
    actor: Actor
    draft_id: UUID
    project_id: UUID
    command_id: UUID
    version: int
    grant_id: UUID
    task_id: UUID | None


def _prepare(
    tx: Tx, actor: Actor, draft_id: UUID, project_id: UUID, command_id: UUID,
    version: int | None, grant_id: UUID | None, task_id: UUID | None,
) -> tuple[_Delegation, ModelCall] | DraftPreview:
    if version is None:
        row = tx.execute(
            "SELECT version FROM private_drafts WHERE id=%s AND org_id=%s AND owner_id=%s",
            (draft_id, actor.org_id, actor.owner_id),
        ).fetchone()
        if not row:
            raise PolicyDenied("draft_unavailable", missing=True)
        version = row["version"]
    current, values = read_delegated_fields(
        tx, actor, draft_id, project_id, command_id=command_id, expected_version=version,
    )
    if grant_id is not None and current != grant_id:
        raise PolicyDenied("grant_changed")
    run = _Delegation(actor, draft_id, project_id, command_id, version, current, task_id)
    inserted = tx.execute(
        """INSERT INTO personal_runs
               (org_id, command_id, owner_id, project_id, assistant_id, grant_id, source_version, task_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING command_id""",
        (actor.org_id, command_id, actor.owner_id, project_id, actor.id, current, version, task_id),
    ).fetchone()
    fields = tuple(sorted(values))
    if not inserted:
        previous = tx.execute(
            """SELECT r.draft_id, r.call_log_id, c.status, c.reason, r.task_id FROM personal_runs r
               LEFT JOIN model_calls c ON c.id=r.call_log_id AND c.org_id=r.org_id
               WHERE r.org_id=%s AND r.command_id=%s AND r.grant_id=%s""",
            (actor.org_id, command_id, current),
        ).fetchone()
        if not previous or previous["task_id"] != task_id or not previous["status"]:
            raise HTTPException(409, "此操作已在处理中，请刷新查看结果")
        return DraftPreview(previous["status"], previous["draft_id"], fields,
                            previous["call_log_id"], previous["reason"])
    return run, ModelCall(
        org_id=actor.org_id, role="personal", goal="整理委托人指定的需求字段，保留原意，供本人预览。",
        input_refs=tuple(f"draft:{draft_id}:v{version}:{name}" for name in fields),
        inputs=values,
        output_schema={
            "type": "object", "additionalProperties": False, "required": list(fields),
            "properties": {name: {"type": "string", "minLength": 1, "maxLength": 4000} for name in fields},
        },
    )


def _valid_output(output: dict, fields: tuple[str, ...]) -> bool:
    # A response has no action, tool or permission channel. Each delegated field
    # must be plain text and safe to persist in PostgreSQL.
    return isinstance(output, dict) and output.keys() == set(fields) and all(
        isinstance(value, str) and 0 < len(value) <= 4000 and value.strip() and "\0" not in value
        and all(not 0xD800 <= ord(char) <= 0xDFFF for char in value)
        for value in output.values()
    )


def _finish(
    tx: Tx, run: _Delegation, call: ModelCall, result: ModelResult | None, reason: str | None,
    check_session: Callable[[Tx], None] | None, simulated: bool, lease: Lease,
) -> DraftPreview:
    actor = run.actor
    fields = tuple(sorted(call.inputs))
    generated = None
    lock_organization(tx, actor.org_id)
    if reason is None:
        try:
            if check_session:
                check_session(tx)
            # Replaying the original read checks current membership, grants,
            # draft version and field digest without consuming another slot.
            read_delegated_fields(tx, actor, run.draft_id, run.project_id, command_id=run.command_id,
                                  expected_version=run.version)
        except HTTPException:
            reason = "authorization_changed"
            record_denial(tx, actor, "personal.write", reason, run.draft_id, run.project_id)
    if reason is None:
        generated = uuid4()
        if not complete(tx, lease, generated):
            generated, reason = None, "authorization_changed"
    if generated is not None:
        values = result.output
        tx.execute(
            """INSERT INTO private_drafts (id, org_id, owner_id, goal, checks, technical_agreement, private_note)
               VALUES (%s,%s,%s,%s,%s,%s,'')""",
            (generated, actor.org_id, actor.owner_id, values.get("goal", "助理整理的项目资料"),
             values.get("checks", ""), values.get("technical_agreement", "")),
        )
    else:
        fail(tx, lease, reason)
    log_id = log_call(tx, actor, run.project_id, call, result, reason=reason, task_id=run.task_id, simulated=simulated)
    tx.execute(
        """UPDATE personal_runs SET call_log_id=%s, draft_id=%s
           WHERE org_id=%s AND command_id=%s""",
        (log_id, generated, actor.org_id, run.command_id),
    )
    return DraftPreview("blocked" if reason else "completed", generated, fields, log_id, reason)


def draft_brief(
    actor: Actor, draft_id: UUID, project_id: UUID, model: ModelPort, *,
    transaction=transaction, command_id: UUID | None = None, expected_version: int | None = None,
    grant_id: UUID | None = None, task_id: UUID | None = None,
    check_session: Callable[[Tx], None] | None = None,
) -> DraftPreview:
    """Keep the provider outside both transactions so a revocation can win."""
    command_id = command_id or uuid4()
    with transaction() as tx:
        lock_organization(tx, actor.org_id)
        if check_session:
            check_session(tx)
        prior = tx.execute("SELECT task_id FROM personal_runs WHERE org_id=%s AND command_id=%s",
                           (actor.org_id, command_id)).fetchone()
        if prior:
            return _prepare(tx, actor, draft_id, project_id, command_id, expected_version,
                            grant_id, prior["task_id"])
        lease = preparation(tx, actor, project_id, "personal", draft_id, actor.owner_id)
        if task_id and (not lease or task_id != lease.task_id):
            raise PolicyDenied("task_unavailable")
        permit = lease and reserve_call(tx, lease, "personal_model", command_id=command_id)
        if permit:
            run, call = _prepare(tx, actor, draft_id, project_id, command_id, expected_version,
                                 grant_id, lease.task_id)
    if not permit:
        raise HTTPException(409, "助理任务暂停、执行中或额度不足，请查看委托记录")
    reason = None
    fields = tuple(call.inputs)
    try:
        result = model.complete(call)
        if not _valid_output(result.output, fields):
            reason = "invalid_response"
    except ModelError as exc:
        result, reason = exc.result, exc.reason
    except TimeoutError:
        result, reason = None, "timeout"
    with transaction() as tx:
        return _finish(tx, run, call, result, reason, check_session, model.simulated, lease)


def generated_scope(tx: Tx, owner: Actor, draft_id: UUID) -> dict | None:
    return tx.execute(
        """SELECT r.project_id, g.draft_id AS source_id, g.fields, c.simulated,
                  (a.enabled AND g.revoked_at IS NULL AND g.expires_at > clock_timestamp()
                   AND NOT EXISTS (
                       SELECT 1 FROM private_grants d WHERE d.draft_id=g.draft_id AND d.project_id=g.project_id
                         AND d.assistant_id=g.assistant_id AND d.decision='deny'
                         AND d.revoked_at IS NULL AND d.expires_at > clock_timestamp()
                   )) AS active
           FROM personal_runs r JOIN private_grants g ON g.id=r.grant_id AND g.org_id=r.org_id
           JOIN actors a ON a.id=r.assistant_id AND a.org_id=r.org_id
           JOIN model_calls c ON c.id=r.call_log_id AND c.org_id=r.org_id
           WHERE r.org_id=%s AND r.owner_id=%s AND r.draft_id=%s FOR SHARE OF g, a""",
        (owner.org_id, owner.id, draft_id),
    ).fetchone()


def check_generated_share(scope: dict | None, project_id: UUID, fields: list[str]) -> None:
    if scope and (not scope["active"] or scope["project_id"] != project_id or set(fields) - set(scope["fields"])):
        raise PolicyDenied("grant_changed")


def register_personal_routes(app: FastAPI) -> None:
    @app.post("/grants/{grant_id}/draft")
    def prepare(request: Request, grant_id: UUID, command_id: Annotated[UUID, Form()],
                expected_version: Annotated[int, Form(ge=1)], csrf_token: Annotated[str | None, Form()] = None):
        with app.state.transaction() as tx:
            owner = check_org_write(tx, request, csrf_token).actor
            grant = tx.execute(
                """SELECT draft_id, project_id, assistant_id,
                          revoked_at IS NULL AND expires_at>clock_timestamp() AS active FROM private_grants
                   WHERE org_id=%s AND owner_id=%s AND id=%s AND decision='allow'""",
                (owner.org_id, owner.id, grant_id),
            ).fetchone()
            if not grant:
                raise PolicyDenied("grant_unavailable", missing=True)
            if not grant["active"]:
                raise PolicyDenied("grant_unavailable")
        actor = Actor(grant["assistant_id"], owner.org_id, "personal", owner.id)

        def check_session(tx: Tx) -> None:
            if check_org_write(tx, request, csrf_token).actor != owner:
                raise PolicyDenied("member_unavailable")

        preview = draft_brief(
            actor, grant["draft_id"], grant["project_id"], app.state.model,
            transaction=app.state.transaction, command_id=command_id, expected_version=expected_version,
            grant_id=grant_id, check_session=check_session,
        )
        if not preview.draft_id:
            return RedirectResponse(f"/private?draft_id={grant['draft_id']}#history-title", 303)
        params = urlencode({"draft_id": preview.draft_id, "project_id": grant["project_id"],
                            "fields": preview.fields}, doseq=True)
        return RedirectResponse(f"/private?{params}#share-preview", 303)
