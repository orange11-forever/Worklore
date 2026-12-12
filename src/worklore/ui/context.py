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
        SELECT p.id, p.name, m.role
        FROM project_members AS m
        JOIN projects AS p ON p.id = m.project_id
        WHERE m.actor_id = %s AND m.org_id = %s
        ORDER BY p.name, p.id
        """,
        (actor.id, actor.org_id),
    ).fetchall() if org else []
    projects = tuple(
        NavProject(id=str(row["id"]), name=row["name"], sections=("overview",))
        for row in project_rows
    )
    entries = {"account", "org.create", "org.join"}
    if org:
        entries.update(("inbox", "private"))
        if session.is_admin:
            entries.update(("org.agents", "org.invitations"))
    project_roles: tuple[str, ...] = ()
    if project_id is not None:
        for row in project_rows:
            if row["id"] == project_id:
                project_roles = (row["role"],)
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
        demo=False,
        context_version=session.context_version,
        context_scope=sha256(b"tabs:" + session.session_id).hexdigest()[:24],
    )
