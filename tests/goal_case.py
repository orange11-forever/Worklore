"""Model boundary for deterministic goal tests. All application writes use real routes."""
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
