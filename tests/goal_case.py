"""Deterministic goal tests using M6 routes and the M7 planner service."""
from uuid import uuid4


def configure(s):
    s.agent = s.actors["coordinator"]
    s.start = s.path + "/goals"

    def select(call):
        return {"ranges": [{"id": r["id"], "first": 1, "last": 1} for r in call.inputs["index"]]}

    def analyze(call):
        refs = call.inputs["fragments"]
        return {"goal": "导出名单", "facts": [
                    {"text": "报名 32 人", "id": r["id"], "first": 1, "last": 1} for r in refs],
                "impact": [], "hypotheses": ["可能有分页"], "checks": ["不包含内部备注"],
                "questions": [], "missing": [] if refs else ["缺少证据"]}

    s.answers.update(goal_select=select, goal_analyze=analyze)
    return s


def preview(s):
    return s.get(s.start).text.split('name="preview" value="', 1)[1].split('"', 1)[0]


def fields(s, text="导出报名名单", refs=(), **extra):
    return {"text": text, "refs": list(map(str, refs)), "coordinator_id": str(s.agent.id),
            "preview": preview(s), "command_id": str(uuid4())} | extra


def create(s, **kw):
    result = s.post(s.start, **fields(s, **kw))
    assert result.status_code == 303, result.text
    return result.headers["location"]


def approval(s):
    draft = s.one("SELECT * FROM baseline_drafts ORDER BY created_at DESC LIMIT 1")
    return {"draft_id": str(draft["id"]), "expected_version": draft["revision"],
            "agents": [str(s.agent.id)], "model_limit": 48, "command_id": str(uuid4()), "preview": preview(s)}


def confirmed(case, *, agents=("coordinator", "engineering", "testing"), source=None):
    from tests.workflow import Scenario
    from worklore.goals.contracts import WriteRequest
    from worklore.goals.plan import Step
    from worklore.goals.scope import load_goal

    s = configure(source or Scenario(case))
    s.goal_path = create(s, refs=[ref.id for ref in s.files().values()] if source else [s.share()])
    params = approval(s) | {"agents": [str(s.actors[a].id) for a in agents]}
    result = s.post(s.goal_path + "/confirm", **params)
    assert result.status_code == 303, result.text
    s.baseline_id = s.one("SELECT id FROM baselines WHERE draft_id=%s", (params["draft_id"],))["id"]
    with s.tx() as tx:
        s.goal = load_goal(tx, s.owner, s.baseline_id)
    s.brief = s.goal.brief_id
    version = s.one("SELECT version FROM briefs WHERE id=%s", (s.brief,))["version"]
    s.plan_write = WriteRequest(s.owner, uuid4(), version, preview(s))
    s.steps = tuple(
        Step(key=key, purpose=purpose, operation=op, requires=deps, executor_id=s.actors[role].id,
             responsible_id=s.owner.id, source_ids=tuple(r.id for r in s.goal.refs), check_ids=(1,),
             reason="有项目读取权限和对应角色")
        for key, purpose, op, role, deps in [
            ("inspect_ui", "检查页面", "investigate", "engineering", ()),
            ("inspect_query", "核对查询", "investigate", "coordinator", ()),
            ("summary", "汇总影响", "synthesize", "coordinator", ("inspect_ui", "inspect_query")),
            ("check", "独立核对", "challenge", "testing", ("summary",)),
        ]
    )
    s.step_keys = tuple(step.key for step in s.steps)
    s.answers["goal_plan"] = {"steps": [step.model_dump(mode="json") for step in s.steps]}
    return s


def planned(case, *, activate=True):
    from worklore.goals import planner

    s = confirmed(case)
    s.plan_id = planner.propose(s.tx, s, s.plan_write, s.baseline_id)
    return s
