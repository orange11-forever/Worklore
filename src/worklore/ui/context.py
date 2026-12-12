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
    identity_row = tx.execute(
        """
        SELECT o.id AS org_id, o.name AS org_name, a.slug AS username
        FROM actors AS a
        JOIN organizations AS o ON o.id = a.org_id
        WHERE a.id = %s AND a.org_id = %s
        """,
        (actor.id, actor.org_id),
    ).fetchone()
    project_rows = tx.execute(
        """
        SELECT p.id, p.name, m.role
        FROM project_members AS m
        JOIN projects AS p ON p.id = m.project_id
        WHERE m.actor_id = %s AND m.org_id = %s
        ORDER BY p.name, p.id
        """,
        (actor.id, actor.org_id),
    ).fetchall()

    org = OrgOption(
        id=str(identity_row["org_id"]),
        name=identity_row["org_name"],
        role="admin" if session.is_admin else "member",
        status="active",
        pending=False,
    )
    projects = tuple(
        NavProject(id=str(row["id"]), name=row["name"], sections=("overview",))
        for row in project_rows
    )
    entries = (
        frozenset({"inbox", "private", "org.agents"})
        if session.is_admin
        else frozenset({"inbox", "private"})
    )
    project_roles: tuple[str, ...] = ()
    if project_id is not None:
        for row in project_rows:
            if row["id"] == project_id:
                project_roles = (row["role"],)
                break

    return Shell(
        display_name=session.display_name,
        username=identity_row["username"],
        actor_id=str(actor.id),
        csrf_token=session.csrf_token,
        theme=theme_preference(request),
        org=org,
        orgs=(org,),
        inbox_count=0,
        projects=projects,
        entries=entries,
        current=current,
        project_roles=project_roles,
        demo=False,
        context_version=None,
    )
