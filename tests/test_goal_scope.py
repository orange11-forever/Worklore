from uuid import uuid4

import pytest
from fastapi import HTTPException

from tests.workflow import Scenario


def test_new_goal_rejected_by_legacy_routes(case, fresh_dsn):
    from worklore.pilot.evidence import collect
    s = Scenario(case)
    base = s.baseline()
    with s.tx() as tx:
        tx.execute("UPDATE briefs SET workflow='project', title='M6-FORBIDDEN' WHERE id=%s", (s.brief,))
    assert s.post(f"/briefs/{s.brief}/plan", version=3, coverage_owner=str(s.owner.id),
                  technical_owner=str(s.peer.id), reviewer=str(s.peer.id)).status_code == 404
    assert s.post(f"/briefs/{s.brief}/subscribe", follow="true").status_code == 404
    with pytest.raises(ValueError):
        collect(s.project, base["id"], dsn=fresh_dsn)
    assert not s.one("SELECT 1 FROM tasks WHERE baseline_id IS NOT NULL")


def test_old_grant_cannot_reopen_refs(case):
    from worklore.goals.scope import record_source, resolve_refs

    s = Scenario(case)
    agent = s.actors["coordinator"]
    share = s.share("项目约定")
    with s.tx() as tx:
        ref = record_source(tx, s.org, s.project, "share", str(share), "1", "项目约定")
        assert resolve_refs(tx, s.owner, s.project, (ref.id,)) == (ref,)
        assert resolve_refs(tx, agent, s.project, (ref.id,)) == (ref,)
        for actor, project in [(s.owner, uuid4()), (s.actors["guest"], s.project)]:
            with pytest.raises(HTTPException) as denied:
                resolve_refs(tx, actor, project, (ref.id,))
            assert denied.value.status_code == 404
        tx.execute("UPDATE agent_configs SET tools='{}' WHERE actor_id=%s", (agent.id,))
        with pytest.raises(HTTPException):
            resolve_refs(tx, agent, s.project, (ref.id,))
        tx.execute("DELETE FROM project_shares WHERE id=%s", (share,))
        with pytest.raises(HTTPException):
            resolve_refs(tx, s.owner, s.project, (ref.id,))


def test_unseen_ref_or_forged_actor_cannot_resolve(case):
    from worklore.goals.scope import resolve_refs
    s = Scenario(case)
    with s.tx() as tx, pytest.raises(HTTPException):
        resolve_refs(tx, s.owner, s.project, (uuid4(),))
