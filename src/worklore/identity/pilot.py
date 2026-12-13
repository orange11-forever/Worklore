from fastapi import HTTPException

from worklore.agents.registry import seed_agent
from worklore.db import Tx
from worklore.identity.accounts import add_member, create_account, resolve_member


def seed_pilot(tx: Tx, lin_password: str, chen_password: str) -> bool:
    # The initial read also starts the caller's transaction. The nested block
    # must be a savepoint so a login conflict cannot leave a partial sample.
    if tx.execute("SELECT 1 FROM organizations WHERE slug = 'pilot'").fetchone():
        return False
    try:
        with tx.transaction():
            return _create_pilot(tx, lin_password, chen_password)
    except HTTPException as exc:
        if exc.status_code == 409:
            raise ValueError("试点用户名已被使用，未创建试点组织或修改已有账号") from None
        raise ValueError(exc.detail) from None


def _create_pilot(tx: Tx, lin_password: str, chen_password: str) -> bool:
    org = tx.execute(
        """
        INSERT INTO organizations (slug, name) VALUES ('pilot', '试点团队')
        ON CONFLICT (slug) DO NOTHING RETURNING id
        """
    ).fetchone()
    if org is None:
        return False

    org_id = org["id"]
    humans = [
        ("lin", "林悦", lin_password, "owner", "lin-assistant", "林悦的助理"),
        ("chen", "陈舟", chen_password, "technical", "chen-assistant", "陈舟的助理"),
    ]
    members = []
    for slug, name, password, role, assistant_slug, assistant_name in humans:
        account = create_account(tx, slug, name, password)
        add_member(tx, account, org_id, "owner" if role == "owner" else "member", slug=slug)
        human = resolve_member(tx, account, org_id)
        tx.execute(
            """
            UPDATE actors SET slug = %s, display_name = %s
            WHERE org_id = %s AND owner_id = %s AND is_default_assistant
            """,
            (assistant_slug, assistant_name, org_id, human.id),
        )
        members.append((human.id, role))

    for slug, name in [
        ("coordinator", "项目协调智能体"),
        ("engineering", "研发智能体"),
        ("testing", "测试智能体"),
    ]:
        agent = tx.execute(
            """
            INSERT INTO actors (org_id, kind, slug, display_name)
            VALUES (%s, 'org_agent', %s, %s) RETURNING id
            """,
            (org_id, slug, name),
        ).fetchone()
        seed_agent(tx, agent["id"], slug)
        members.append((agent["id"], slug))
    project = tx.execute(
        """
        INSERT INTO projects (org_id, slug, name) VALUES (%s, 'product-pilot', '产品研发试点')
        RETURNING id
        """,
        (org_id,),
    ).fetchone()
    with tx.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO project_members (project_id, org_id, actor_id) VALUES (%s, %s, %s)",
            [(project["id"], org_id, actor_id) for actor_id, _ in members],
        )
        cursor.executemany(
            """INSERT INTO project_role_assignments (project_id, org_id, actor_id, role)
               VALUES (%s, %s, %s, %s)""",
            [(project["id"], org_id, actor_id, role) for actor_id, role in members],
        )
    return True
