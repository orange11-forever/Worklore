from collections import Counter
from hashlib import sha256
from uuid import UUID

from fastapi import Request

from worklore.db import Tx
from worklore.identity.session import Session
from worklore.ui.shell import NavProject, OrgOption, Shell, theme_preference


def build_shell(
    tx: Tx,
    request: Request,
    session: Session,
    *,
    current: str,
    project_id: UUID | None = None,
) -> Shell:
    actor = session.actor
    memberships = tx.execute(
        """SELECT o.id, o.name, m.role FROM org_memberships AS m
           JOIN organizations AS o ON o.id = m.org_id
           JOIN actors AS a ON a.id = m.actor_id AND a.org_id = m.org_id
           WHERE m.account_id = %s AND m.status = 'active' AND a.enabled
           ORDER BY o.name, o.id""",
        (session.account_id,),
    ).fetchall()
    names = Counter(row["name"] for row in memberships)
    orgs = tuple(
        OrgOption(id=str(row["id"]), name=row["name"], role=row["role"], status="active", pending=False,
                  disambiguate=names[row["name"]] > 1)
        for row in memberships
    )
    org = next((item for item in orgs if actor and item.id == str(actor.org_id)), None)
    project_rows = tx.execute(
        """
        SELECT p.id, p.name, p.slug, array_agg(r.role ORDER BY r.role) AS roles
        FROM project_role_assignments AS r
        JOIN projects AS p ON p.id = r.project_id AND p.org_id = r.org_id
        WHERE r.actor_id = %s AND r.org_id = %s
        GROUP BY p.id
        ORDER BY p.name, p.id
        """,
        (actor.id, actor.org_id),
    ).fetchall() if org else []
    project_names = Counter(row["name"] for row in project_rows)
    projects = tuple(
        NavProject(
            id=str(row["id"]),
            name=row["name"] if project_names[row["name"]] == 1 else f"{row['name']} · @{row['slug']}",
            sections=("overview", "knowledge", "members", "agents") if "owner" in row["roles"] else (
                "overview", "knowledge",
            ),
        )
        for row in project_rows
    )
    entries = {"account", "org.create", "org.join"}
    if org:
        entries.update(("inbox", "private", "org.members"))
        if session.is_admin:
            entries.update(("org.agents", "org.invitations", "project.create"))
    project_roles: tuple[str, ...] = ()
    if project_id is not None:
        for row in project_rows:
            if row["id"] == project_id:
                project_roles = tuple(row["roles"])
                break

    return Shell(
        display_name=session.display_name,
        username=session.login,
        actor_id=str(actor.id) if org else None,
        csrf_token=session.csrf_token,
        theme=theme_preference(request),
        org=org,
        orgs=orgs,
        inbox_count=0,
        projects=projects,
        entries=frozenset(entries),
        current=current,
        project_roles=project_roles,
        demo=bool(getattr(getattr(request.app.state, "model", None), "simulated", False)),
        context_version=session.context_version,
        context_scope=sha256(b"tabs:" + session.session_id).hexdigest()[:24],
    )
