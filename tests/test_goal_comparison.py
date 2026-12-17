"""A/B/C use disposable Git repositories. Only ModelPort is simulated."""

from uuid import uuid4

import pytest

from tests.goal_case import approval, configure, create, preview
from tests.source_case import SourceCase
from tests.test_goal_replan import current
from worklore.goals import decisions, planner, replan
from worklore.goals.contracts import WriteRequest
from worklore.sources import catalog
from worklore.worker import run_once

REQUEST = "导出符合筛选条件的名单，保留排序，隐藏内部备注"


def setup_project(s, variant):
    roles = ("coordinator", "engineering", "testing")
    source = "src/export.py" if variant == "A" else "src/query.py"
    (s.repo / source).write_text(
        "def export_all(filters, sort): ..."
        if variant == "A"
        else "def query(filters, sort, page, limit=20): ...",
        encoding="utf8",
    )
    (s.repo / "guide.md").write_text(
        "按原排序" if variant == "C" else "按原排序，范围为全部匹配项", encoding="utf8"
    )
    s.git("add", ".")
    s.git("commit", "-m", "project inputs")
    s.register()
    agents = tuple(s.actors[role].id for role in roles)
    with s.tx() as tx:
        version = catalog.approve(tx, WriteRequest(s.owner, uuid4(), 1), s.binding)
        catalog.enable(tx, WriteRequest(s.owner, uuid4(), version), s.binding, (s.owner.id, *agents))
    s.refresh()
    files = s.files()
    ids = [files[path].id for path in (source, "guide.md", "src/index.py")]

    def analyze(call):
        return {
            "goal": REQUEST,
            "facts": [{"text": f["text"], "id": f["id"], "first": 1, "last": 1} for f in call.inputs["fragments"]],
            "impact": [],
            "hypotheses": [],
            "questions": [],
            "checks": ["匹配范围、顺序和备注字段均符合约定"],
            "missing": [],
        }

    s.answers["goal_analyze"] = analyze
    s.goal_path = create(s, text=REQUEST, refs=ids)
    assert (
        s.post(s.goal_path + "/confirm", **(approval(s) | {"agents": list(map(str, agents))})).status_code == 303
    )
    base = s.one("SELECT * FROM baselines")
    s.baseline_id = base["id"]
    version = s.one("SELECT version FROM briefs")["version"]

    def make_plan(call):
        reuse = any(ref["name"] == "src/export.py" for ref in call.inputs["index"])
        return {
            "steps": [
                {
                    "key": k,
                    "purpose": purpose,
                    "operation": op,
                    "executor_id": str(s.actors[role].id),
                    "responsible_id": str(s.owner.id),
                    "requires": deps,
                    "source_ids": list(map(str, ids)),
                    "check_ids": [1],
                    "reason": "已授权的项目角色",
                }
                for k, purpose, op, role, deps in [
                    ("privacy", "核对隐私字段", "investigate", "coordinator", []),
                    ("paging", "检查导出组件复用" if reuse else "调查分页取数", "investigate", "engineering", []),
                    ("summary", "汇总建议", "synthesize", "coordinator", ["privacy", "paging"]),
                    ("check", "独立核对", "challenge", "testing", ["summary"]),
                ]
            ]
        }

    s.answers["goal_plan"] = make_plan
    s.plan_id = planner.propose(s.tx, s, WriteRequest(s.owner, uuid4(), version, preview(s)), s.baseline_id)
    return source, ids


@pytest.mark.parametrize("variant", ["A", "B", "C", "B-mid"])
def test_offline_comparison(case, tmp_path, monkeypatch, variant):
    s = configure(SourceCase(case, tmp_path, monkeypatch))
    source, ids = setup_project(s, variant)

    def finding(call):
        inputs = call.inputs
        sources = {item["name"]: item for item in inputs["sources"]}
        refs = [item["id"] for item in sources.values()]
        gaps = []
        if inputs["key"] == "paging":
            if "src/export.py" in sources:
                summary = "复用 export_all，核对字段映射"
            elif inputs.get("changes"):
                assert any(change["reason"] == "页面显示20条，实际匹配32条" for change in inputs["changes"])
                summary = "增加跨页检查，20+12 条去重后核对顺序"
            elif inputs["answers"]:
                summary = "按约定遍历分页取数并保持筛选与排序"
            else:
                summary = "尚缺导出范围"
                gaps = [
                    {
                        "check_id": 1,
                        "fact": "range",
                        "question": "当前页还是所有匹配项？",
                        "refs": refs,
                        "candidates": [str(s.agent.id)],
                        "impact": "决定是否跨页取数",
                    }
                ]
        else:
            summary = {"privacy": "排除内部备注", "summary": "核对取数、排序与字段", "check": "独立核对通过"}[
                inputs["key"]
            ]
        return {
            "summary": summary,
            "refs": refs,
            "check_ids": [1],
            "gaps": gaps,
            "verdict": "verified" if inputs["key"] == "check" else "observed",
        }

    def reply(call):
        for row in call.inputs["sources"]:
            if "全部匹配项" in row["text"]:
                return {
                    "conclusion": "全部匹配项",
                    "refs": [row["id"]],
                    "unresolved": [],
                    "spans": [{"id": row["id"], "first": 1, "last": 1}],
                }
        return {"conclusion": "约定缺失", "refs": [], "unresolved": ["当前页还是所有匹配项？"]}

    s.answers.update(goal_investigate=finding, goal_synthesize=finding, goal_challenge=finding, goal_reply=reply)

    def drain():
        for _ in range(12):
            if not run_once(s.tx, s):
                return
        pytest.fail("worker did not become idle")

    if variant == "B-mid":
        for _ in range(5):
            assert run_once(s.tx, s)
        assert current(s)["check"]["state"] == "ready"
    else:
        drain()
    old = current(s)
    assert old["privacy"]["state"] == "done"
    used = {"B": 9, "B-mid": 8}.get(variant, 7)
    assert s.one("SELECT used,reserved FROM goal_usage") == {"used": used, "reserved": 0}
    assert s.one("""SELECT count(*) n FROM model_calls WHERE simulated AND call_id IS NOT NULL
                    AND actor_id IS NOT NULL AND status='completed'""")["n"] == len(s.calls)
    assert source in str([c.inputs for c in s.calls if c.role == "goal_investigate"])
    with s.tx() as tx:
        assert len(decisions.inbox(tx, s.owner)) == int(variant == "C")
    if variant == "C":
        assert old["paging"]["state"] == "waiting"
        assert s.one("SELECT count(*) n FROM goal_replies")["n"] == 2
        return
    assert old["check"]["state"] == ("ready" if variant == "B-mid" else "done")
    paging = s.one("SELECT * FROM goal_findings WHERE task_id=%s", (old["paging"]["id"],))
    assert ids[0] in paging["refs"]
    if variant == "A":
        assert "复用" in paging["summary"]
        assert not s.one("SELECT 1 FROM goal_questions")
        return
    assert "遍历分页" in paging["summary"]
    assert s.one("SELECT status FROM goal_questions")["status"] == "resolved"
    with s.tx() as tx:
        replan.enqueue(tx, old["paging"]["id"], "页面显示20条，实际匹配32条", keys=("paging",), source_id=ids[2])
    s.answers["goal_replan"] = lambda call: {
        "steps": call.inputs["steps"],
        "reason": "分页边界需补查",
        "estimated_calls": 3,
        "check_ids": [1],
    }
    drain()
    after = current(s)
    assert old["privacy"]["id"] == after["privacy"]["id"]
    assert all(old[k]["id"] != after[k]["id"] for k in ("paging", "summary", "check"))
    assert after["check"]["state"] == "done"
    assert s.one("SELECT used,reserved FROM goal_usage") == {"used": used + 4, "reserved": 0}
    assert next(c for c in s.calls if c.role == "goal_replan").inputs["reason"] == "页面显示20条，实际匹配32条"
    assert (
        "跨页" in s.one("SELECT summary FROM goal_findings WHERE task_id=%s", (after["paging"]["id"],))["summary"]
    )
    assert s.one("SELECT count(*) n FROM task_runs WHERE task_id=%s", (after["privacy"]["id"],))["n"] == 1
    assert not s.one("SELECT 1 FROM deliveries")
    assert s.git("status", "--porcelain") == ""
