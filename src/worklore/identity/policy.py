from uuid import UUID

from fastapi import HTTPException

from worklore.db import Tx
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
        """SELECT p.name, p.version, p.tool_call_limit, m.role, m.membership_id
           FROM projects AS p JOIN project_members AS m ON m.project_id = p.id AND m.org_id = p.org_id
           WHERE p.id = %s AND p.org_id = %s AND m.actor_id = %s
             AND m.role IN ('owner', 'technical') FOR SHARE OF p, m""",
        (project_id, org_id, owner_id),
    ).fetchone()
    if row is None:
        raise PolicyDenied("project_unavailable", missing=True)
    return row


def owned_draft(tx: Tx, owner: Actor, draft_id: UUID, *, exclusive: bool = False):
    draft_lock = "NO KEY UPDATE" if exclusive else "SHARE"
    draft = tx.execute(
        f"""SELECT d.* FROM private_drafts AS d
           JOIN actors AS a ON a.id = d.owner_id AND a.org_id = d.org_id
           WHERE d.id = %s AND d.org_id = %s AND d.owner_id = %s
             AND a.kind = 'human' AND a.enabled FOR {draft_lock} OF d FOR SHARE OF a""",
        (draft_id, owner.org_id, owner.id),
    ).fetchone() if owner.kind == "human" else None
    if draft is None:
        raise PolicyDenied("draft_unavailable", missing=True)
    return draft


def authorize(tx: Tx, actor: Actor, action: str, resource_id: UUID, project_id: UUID) -> UUID:
    """Reserve one call for a personal assistant under the draft preparation policy."""
    if action != DRAFT_READ or actor.kind != "personal" or actor.owner_id is None:
        raise PolicyDenied("action_unavailable")

    draft = tx.execute(
        """SELECT d.id FROM private_drafts AS d
           JOIN actors AS owner ON owner.id = d.owner_id AND owner.org_id = d.org_id
           JOIN actors AS assistant ON assistant.owner_id = owner.id AND assistant.org_id = owner.org_id
           WHERE d.id = %s AND d.org_id = %s AND d.owner_id = %s
             AND owner.kind = 'human' AND owner.enabled
             AND assistant.id = %s AND assistant.kind = 'personal' AND assistant.enabled
           FOR NO KEY UPDATE OF d FOR SHARE OF owner, assistant""",
        (resource_id, actor.org_id, actor.owner_id, actor.id),
    ).fetchone()
    if draft is None:
        raise PolicyDenied("draft_unavailable", missing=True)
    project = project_scope(tx, actor.org_id, actor.owner_id, project_id)

    grants = tx.execute(
        """SELECT id, decision, used_calls, call_limit,
                  revoked_at IS NULL AND expires_at > clock_timestamp() AS active
           FROM private_grants WHERE draft_id = %s AND assistant_id = %s AND project_id = %s
             AND action = %s AND purpose = %s AND tool = %s
           ORDER BY created_at DESC, id FOR UPDATE""",
        (resource_id, actor.id, project_id, action, PREPARE_BRIEF, PERSONAL_MODEL),
    ).fetchall()
    if any(grant["active"] and grant["decision"] == "deny" for grant in grants):
        raise PolicyDenied("explicit_denial")
    if sum(grant["used_calls"] for grant in grants) >= project["tool_call_limit"]:
        raise PolicyDenied("project_budget_exhausted")
    # The latest allowance defines the scope even after it expires, runs out, or is revoked.
    grant = next((item for item in grants if item["decision"] == "allow"), None)
    if grant and grant["active"] and grant["used_calls"] < grant["call_limit"]:
        result = tx.execute(
            """UPDATE private_grants SET used_calls = used_calls + 1
               WHERE id = %s AND expires_at > clock_timestamp() RETURNING id""",
            (grant["id"],),
        ).fetchone()
        if result:
            return result["id"]
    raise PolicyDenied("grant_unavailable")


def read_delegated_fields(tx: Tx, actor: Actor, draft_id: UUID, project_id: UUID) -> tuple[UUID, dict[str, str]]:
    grant_id = authorize(tx, actor, DRAFT_READ, draft_id, project_id)
    fields = tx.execute(
        """SELECT jsonb_object_agg(
               field, CASE field WHEN 'goal' THEN d.goal WHEN 'checks' THEN d.checks
                   WHEN 'technical_agreement' THEN d.technical_agreement END
           ) AS values
           FROM private_grants AS g JOIN private_drafts AS d ON d.id = g.draft_id
           CROSS JOIN LATERAL unnest(g.fields) AS selected(field)
           WHERE g.id = %s""",
        (grant_id,),
    ).fetchone()["values"]
    return grant_id, fields
