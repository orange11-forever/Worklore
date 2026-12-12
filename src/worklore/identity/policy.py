import json
from hashlib import sha256
from uuid import UUID, uuid4

from fastapi import HTTPException

from worklore.db import Tx
from worklore.identity.commands import Command, expect_version
from worklore.identity.session import Actor

DRAFT_READ = "draft.read"
PREPARE_BRIEF = "prepare_brief"
PERSONAL_MODEL = "personal_model"
SHAREABLE = {"goal": "目标", "checks": "验收项", "technical_agreement": "技术约定"}


class PolicyDenied(HTTPException):
    def __init__(self, reason: str, *, missing: bool = False):
        self.reason = reason
        super().__init__(404 if missing else 403, "指定对象不可用" if missing else "当前授权不允许此操作")


def record_denial(tx: Tx, actor: Actor, action: str, reason: str,
                  resource_id: UUID | None = None, project_id: UUID | None = None) -> None:
    tx.execute(
        """INSERT INTO private_denials (org_id, actor_id, action, resource_id, project_id, reason)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (actor.org_id, actor.id, action, resource_id, project_id, reason),
    )


def selected_fields(fields: list[str]) -> list[str]:
    if not 1 <= len(fields) <= len(SHAREABLE) or len(set(fields)) != len(fields) or set(fields) - SHAREABLE.keys():
        raise HTTPException(422, "请选择至少一个可用字段，且每项仅可选择一次")
    return [field for field in SHAREABLE if field in fields]


def project_scope(tx: Tx, org_id: UUID, owner_id: UUID, project_id: UUID):
    row = tx.execute(
        """SELECT p.name, p.slug, p.version, p.tool_call_limit, m.role, m.membership_id
           FROM projects AS p JOIN project_members AS m ON m.project_id = p.id AND m.org_id = p.org_id
           WHERE p.id = %s AND p.org_id = %s AND m.actor_id = %s
             AND m.role IN ('owner', 'technical') FOR SHARE OF p, m""",
        (project_id, org_id, owner_id),
    ).fetchone()
    if row is None:
        raise PolicyDenied("project_unavailable", missing=True)
    return row


def _lock_owner_account(tx: Tx, org_id: UUID, owner_id: UUID) -> UUID:
    # Profile writes lock the account before updating actors. Lock only the
    # account here, then recheck its membership under the draft query's locks.
    row = tx.execute(
        """SELECT c.id FROM accounts c JOIN org_memberships m ON m.account_id = c.id
           WHERE m.org_id = %s AND m.actor_id = %s AND m.status = 'active' AND c.enabled
           FOR SHARE OF c""",
        (org_id, owner_id),
    ).fetchone()
    if row is None:
        raise PolicyDenied("draft_unavailable", missing=True)
    return row["id"]


def owned_draft(tx: Tx, owner: Actor, draft_id: UUID, *, exclusive: bool = False):
    if owner.kind != "human":
        raise PolicyDenied("draft_unavailable", missing=True)
    account_id = _lock_owner_account(tx, owner.org_id, owner.id)
    draft_lock = "NO KEY UPDATE" if exclusive else "SHARE"
    draft = tx.execute(
        f"""SELECT d.* FROM private_drafts AS d
           JOIN actors AS a ON a.id = d.owner_id AND a.org_id = d.org_id
           JOIN org_memberships m ON m.actor_id = a.id AND m.org_id = a.org_id
           WHERE d.id = %s AND d.org_id = %s AND d.owner_id = %s
             AND a.kind = 'human' AND a.enabled AND m.status = 'active' AND m.account_id = %s
           FOR {draft_lock} OF d FOR SHARE OF a, m""",
        (draft_id, owner.org_id, owner.id, account_id),
    ).fetchone()
    if draft is None:
        raise PolicyDenied("draft_unavailable", missing=True)
    return draft


def effective_allowance(grants: list[dict], limit: int, *, retry: bool = False) -> dict:
    """Inspect one draft/assistant/project scope, newest first, without spending a call."""
    if any(item["active"] and item["decision"] == "deny" for item in grants):
        raise PolicyDenied("explicit_denial")
    # Never fall back to an older allow after the latest one expires or is revoked.
    grant = next((item for item in grants if item["decision"] == "allow"), None)
    if grant is None or not grant["active"]:
        raise PolicyDenied("grant_unavailable")
    if not retry:
        if sum(item["used_calls"] for item in grants) >= limit:
            raise PolicyDenied("project_budget_exhausted")
        if grant["used_calls"] >= grant["call_limit"]:
            raise PolicyDenied("grant_budget_exhausted")
    return grant


def _delegated_read(tx: Tx, actor: Actor, action: str, resource_id: UUID, project_id: UUID,
                    command_id: UUID | None, expected_version: int | None) -> tuple[UUID, dict[str, str]]:
    if action != DRAFT_READ or actor.kind != "personal" or actor.owner_id is None:
        raise PolicyDenied("action_unavailable")
    if (command_id is None) != (expected_version is None):
        raise HTTPException(422, "重试读取时请同时提供操作编号和草稿版本")

    account_id = _lock_owner_account(tx, actor.org_id, actor.owner_id)
    draft = tx.execute(
        """SELECT d.version FROM private_drafts AS d
           JOIN actors AS owner ON owner.id = d.owner_id AND owner.org_id = d.org_id
           JOIN org_memberships m ON m.actor_id = owner.id AND m.org_id = owner.org_id
           JOIN actors AS assistant ON assistant.owner_id = owner.id AND assistant.org_id = owner.org_id
           WHERE d.id = %s AND d.org_id = %s AND d.owner_id = %s
             AND owner.kind = 'human' AND owner.enabled AND m.status = 'active' AND m.account_id = %s
             AND assistant.id = %s AND assistant.kind = 'personal' AND assistant.enabled
           FOR NO KEY UPDATE OF d FOR SHARE OF owner, assistant, m""",
        (resource_id, actor.org_id, actor.owner_id, account_id, actor.id),
    ).fetchone()
    if draft is None:
        raise PolicyDenied("draft_unavailable", missing=True)
    version = draft["version"] if expected_version is None else expected_version
    command = Command.prepare(actor, command_id or uuid4(), action, [resource_id, project_id, version])
    receipt = command.receipt(tx)
    project = project_scope(tx, actor.org_id, actor.owner_id, project_id)
    expect_version(draft["version"], version)

    grants = tx.execute(
        """SELECT id, version, decision, used_calls, call_limit,
                  revoked_at IS NULL AND expires_at > clock_timestamp() AS active
           FROM private_grants WHERE draft_id = %s AND assistant_id = %s AND project_id = %s
             AND action = %s AND purpose = %s AND tool = %s
           ORDER BY created_at DESC, id FOR UPDATE""",
        (resource_id, actor.id, project_id, action, PREPARE_BRIEF, PERSONAL_MODEL),
    ).fetchall()
    grant = effective_allowance(grants, project["tool_call_limit"], retry=receipt is not None)
    if receipt and (receipt["result_id"] != grant["id"] or receipt["result_version"] != grant["version"]):
        raise PolicyDenied("grant_changed")

    values = tx.execute(
        """SELECT jsonb_object_agg(
               field, CASE field WHEN 'goal' THEN d.goal WHEN 'checks' THEN d.checks
                   WHEN 'technical_agreement' THEN d.technical_agreement END
           ) AS values
           FROM private_grants AS g JOIN private_drafts AS d ON d.id = g.draft_id
           CROSS JOIN LATERAL unnest(g.fields) AS selected(field)
           WHERE g.id = %s AND g.expires_at > clock_timestamp()""",
        (grant["id"],),
    ).fetchone()["values"]
    if values is None:
        raise PolicyDenied("grant_unavailable")
    authority = {
        "role": project["role"], "membership_id": str(project["membership_id"]),
        "project_id": str(project_id), "draft_id": str(resource_id), "draft_version": version,
        "purpose": PREPARE_BRIEF, "tool": PERSONAL_MODEL, "fields": sorted(values),
        "values_digest": sha256(json.dumps(values, sort_keys=True).encode()).hexdigest(),
    }
    if receipt:
        if any(receipt["authority"].get(key) != value for key, value in authority.items()):
            raise PolicyDenied("grant_context_changed")
        return grant["id"], values

    result = tx.execute(
        """UPDATE private_grants SET used_calls = used_calls + 1
           WHERE id = %s AND expires_at > clock_timestamp() RETURNING used_calls""",
        (grant["id"],),
    ).fetchone()
    if result is None:
        raise PolicyDenied("grant_unavailable")
    command.record(tx, grant["id"], grant["version"], authority | {"used_calls": result["used_calls"]})
    return grant["id"], values


def authorize(tx: Tx, actor: Actor, action: str, resource_id: UUID, project_id: UUID, *,
              command_id: UUID | None = None, expected_version: int | None = None) -> UUID:
    """Reserve one call for a personal assistant under the draft preparation policy."""
    grant_id, _ = _delegated_read(tx, actor, action, resource_id, project_id, command_id, expected_version)
    return grant_id


def read_delegated_fields(
    tx: Tx, actor: Actor, draft_id: UUID, project_id: UUID, *,
    command_id: UUID | None = None, expected_version: int | None = None,
) -> tuple[UUID, dict[str, str]]:
    """Read once, or retry the same command against its current authority and draft version."""
    return _delegated_read(tx, actor, DRAFT_READ, draft_id, project_id, command_id, expected_version)
