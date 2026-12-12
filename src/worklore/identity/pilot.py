from worklore.db import Tx
from worklore.identity.session import hash_password


def seed_pilot(tx: Tx, lin_password: str, chen_password: str) -> bool:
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
        human = tx.execute(
            """
            INSERT INTO actors (org_id, kind, slug, display_name, password_hash, is_admin)
            VALUES (%s, 'human', %s, %s, %s, %s) RETURNING id
            """,
            (org_id, slug, name, hash_password(password), role == "owner"),
        ).fetchone()
        tx.execute(
            """
            INSERT INTO actors (org_id, kind, slug, display_name, owner_id)
            VALUES (%s, 'personal', %s, %s, %s)
            """,
            (org_id, assistant_slug, assistant_name, human["id"]),
        )
        members.append((human["id"], role))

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
            "INSERT INTO project_members (project_id, org_id, actor_id, role) VALUES (%s, %s, %s, %s)",
            [(project["id"], org_id, actor_id, role) for actor_id, role in members],
        )
    return True
