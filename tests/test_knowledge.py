from uuid import UUID, uuid4

import pytest

from tests.test_artifacts import Pipeline, code
from tests.workflow import Scenario
from worklore.projects.access import assign_roles
from worklore.worker import run_once

CATEGORY = "列表筛选"
CHECK = "清除单项筛选时，检查其他条件是否保留"


class KnowledgeCase(Pipeline):
    def __init__(self, case, monkeypatch, tmp_path, faulty=True):
        super().__init__(case, monkeypatch, tmp_path, "faulty" if faulty else "fixed")
        self.knowledge = self.path + "/knowledge"
        self.prepare()
        assert run_once(self.tx, self)
        if faulty:
            self.answers["implement"] = {"path": "filter.mjs", "source": code("fixed")}
            assert run_once(self.tx, self)
            assert run_once(self.tx, self)

    def curate(self, action, user="lin", **fields):
        proposal = self.one("SELECT id,version FROM knowledge_proposals")
        return self.post(f"{self.knowledge}/{proposal['id']}", user, proposal["version"], action=action, **fields)

    def new_recommendations(self):
        from worklore.knowledge.checklists import recommend
        with self.tx() as tx:
            return recommend(tx, self.peer, self.project, CATEGORY)

    def hand_off(self):
        with self.tx() as tx:
            assign_roles(tx, self.owner, self.project, self.owner.id, {"collaborator"}, successor_id=self.peer.id)

    def follow_up(self):
        version = self.one("SELECT version FROM projects WHERE id=%s", (self.project,))["version"]
        response = self.post(self.path + "/briefs", "chen", version, title="按标签筛选", category=CATEGORY)
        assert response.status_code == 303, response.text
        self.second = UUID(response.headers["location"].rsplit("#brief-", 1)[1])
        selected = self.share("按标签筛选")
        self.answers["baseline"] = {"goal": "按标签筛选", "checks": ["指定标签", "无标签", "组合条件", CHECK]}
        response = self.post(f"/briefs/{self.second}/propose", "chen", shares=[str(selected)])
        assert response.status_code == 303, response.text
        draft = self.one("SELECT id FROM baseline_drafts WHERE brief_id=%s", (self.second,))["id"]
        return f"/baselines/{draft}/confirm"

    def confirmed_baseline_source(self, brief_id):
        baseline = self.one("SELECT * FROM baselines WHERE brief_id=%s", (brief_id,))
        decision, = baseline["knowledge_decisions"]
        assert decision["decision"] == "adopt" and baseline["checks"].count(CHECK) == 1
        return decision["source_brief_title"], decision["version"]


def test_project_knowledge_requires_membership(case):
    s = Scenario(case)
    assert s.get(s.path + "/knowledge").status_code == 200
    assert s.get(s.path + "/knowledge", "guest").status_code == 404


@pytest.mark.usefixtures("runner_image")
def test_retract_during_adoption(case, monkeypatch, tmp_path):
    s = KnowledgeCase(case, monkeypatch, tmp_path)
    assert s.new_recommendations() == []
    assert CHECK in s.get(s.knowledge).text
    assert CHECK not in s.get(s.knowledge, "chen").text
    assert s.curate("accept", "chen").status_code == 403
    assert s.curate("accept").status_code == 303
    revision, = s.new_recommendations()
    assert revision["number"] == 1 and revision["counterexample"]["actual"]["state"]["status"] == ""
    s.hand_off()
    follow_up = s.follow_up()
    assert str(revision["id"]) in s.get(user="chen").text
    fields = {"knowledge_ids": [str(revision["id"])], "knowledge_seen": [str(revision["id"])]}
    assert s.post(follow_up, "lin", 2, **fields).status_code == 403
    assert s.post(follow_up, "chen", 2, **(fields | {"knowledge_ids": fields["knowledge_ids"] * 2})).status_code == 422

    command = str(uuid4())
    assert s.post(follow_up, "chen", 2, command_id=command, **fields).status_code == 303
    adopted_brief = s.second
    assert s.confirmed_baseline_source(adopted_brief) == ("WL-128", 1)
    skipped_draft = s.follow_up()
    assert s.post(skipped_draft, "chen", 2, knowledge_seen=fields["knowledge_seen"]).status_code == 422
    assert s.post(skipped_draft, "chen", 2, knowledge_seen=fields["knowledge_seen"],
                  knowledge_skip_reason="已在其他验收项覆盖").status_code == 303
    skipped, = s.one("SELECT knowledge_decisions FROM baselines WHERE brief_id=%s", (s.second,))["knowledge_decisions"]
    assert (skipped["decision"], skipped["reason"]) == ("skip", "已在其他验收项覆盖")

    next_draft = s.follow_up()
    assert str(revision["id"]) in s.get(user="chen").text
    assert s.curate("retract", "lin").status_code == 403
    assert s.curate("retract", "chen").status_code == 303
    assert s.new_recommendations() == []
    assert s.confirmed_baseline_source(adopted_brief) == ("WL-128", 1)
    assert s.post(follow_up, "chen", 2, command_id=command, **fields).status_code == 303
    assert s.post(next_draft, "chen", 2, **fields).status_code == 409
    assert str(revision["id"]) not in s.get(user="chen").text


@pytest.mark.usefixtures("runner_image")
def test_discarded_or_cross_project_knowledge_is_unavailable(case, monkeypatch, tmp_path):
    from worklore.knowledge.checklists import recommend
    from worklore.projects.access import create_project

    s = KnowledgeCase(case, monkeypatch, tmp_path)
    assert s.curate("edit", check_text="重置单一筛选须保留其他条件", category=CATEGORY).status_code == 303
    assert s.curate("accept").status_code == 303
    with s.tx() as tx:
        project = create_project(tx, s.owner, "另一项目")
        assert recommend(tx, s.owner, project, CATEGORY) == []
        assert recommend(tx, s.owner, s.project, "另一类别") == []
    proposal = s.one("SELECT id,version FROM knowledge_proposals")
    assert s.post(f"/projects/{project}/knowledge/{proposal['id']}", version=proposal["version"],
                  action="retract").status_code == 404
    assert s.curate("edit", check_text=CHECK, category=CATEGORY).status_code == 303
    assert s.curate("discard").status_code == 303
    assert s.new_recommendations() == []
    assert s.curate("accept").status_code == 409


@pytest.mark.usefixtures("runner_image")
def test_no_counterexample_is_invented_for_first_pass(case, monkeypatch, tmp_path):
    s = KnowledgeCase(case, monkeypatch, tmp_path, faulty=False)
    assert s.one("SELECT count(*) AS n FROM knowledge_proposals")["n"] == 0
