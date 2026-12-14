from uuid import uuid4

import pytest

from tests.workflow import Scenario


@pytest.mark.parametrize("count", [1, 2, 4])
def test_shared_v1(case, count):
    s = Scenario(case)
    s.share("不曾选择")
    s.new()
    path = s.propose(count)
    assert s.calls[0].inputs == {"shares": [{"goal": f"公开需求 {i}"} for i in range(count)]}
    assert s.calls[0].input_refs == tuple(map(str, s.sources))
    assert s.post(path, "chen", version=2).status_code == 403
    assert "WL-128" in s.get("/inbox").text
    assert "WL-128" not in s.get("/inbox", "chen").text
    command = str(uuid4())
    for _ in range(2):
        assert s.post(path, version=2, command_id=command).status_code == 303
    row = s.one("SELECT * FROM baselines")
    assert row["version"] == 1 and len(row["checks"]) == 4 and row["source_ids"] == s.sources
    for user in ("lin", "chen"):
        page = s.get(user=user)
        assert "基线 V1" in page.text and "清除单项" in page.text
        assert f'data-copy="{row["id"]}"' in page.text
        assert "PRIVATE-CANARY" not in page.text
    assert s.get(user="guest").status_code == 404
    assert "WL-128" not in s.get("/inbox", "guest").text


def test_stale_confirmation(case):
    s = Scenario(case)
    s.new()
    first = s.propose()
    latest = s.propose(version=2)
    assert s.post(first, version=2).status_code == 409
    assert s.post(first, version=3).status_code == 409
    assert s.post(latest, version=3).status_code == 303
    s.answers["baseline"] = {"goal": "第二版", "checks": ["另一个目标"]}
    assert s.post(s.propose(version=4), version=5).status_code == 303
    assert s.one("SELECT array_agg(version ORDER BY version) v FROM baselines")["v"] == [1, 2]
    assert "基线 V2" in s.get().text and "基线 V1" in s.get().text


def test_reject_unshared_or_foreign_inputs(case):
    s = Scenario(case)
    s.new()
    other = s.one("INSERT INTO organizations (name,slug) VALUES ('other','other') RETURNING id")["id"]
    project = s.one("INSERT INTO projects (org_id,name,slug) VALUES (%s,'P','p') RETURNING id", (other,))["id"]
    share = s.one("""INSERT INTO project_shares (org_id,project_id,owner_id,source_draft_id,source_version,fields)
        VALUES (%s,%s,%s,%s,1,'{"goal":"foreign"}') RETURNING id""", (other, project, uuid4(), uuid4()))["id"]
    for bad in (share, uuid4()):
        assert s.post(f"/briefs/{s.brief}/propose", shares=[str(s.share()), str(bad)]).status_code == 404
    assert not s.calls
