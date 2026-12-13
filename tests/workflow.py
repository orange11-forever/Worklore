"""Shared pilot fixtures. The only simulated component here is the model."""
from uuid import uuid4

from worklore.identity.accounts import Actor


class Scenario:
    simulated = True

    def __init__(self, case):
        self.case = case
        self.tx = case.app.state.transaction
        self.calls = []
        self.answers = {"baseline": {"goal": "按负责人筛选", "checks": ["指定负责人", "未分配", "组合条件", "清除单项"]}}
        case.app.state.model = self
        with self.tx() as tx:
            project = tx.execute("SELECT * FROM projects WHERE slug='product-pilot'").fetchone()
            self.project, self.org = project["id"], project["org_id"]
            self.actors = {r["slug"]: Actor(r["id"], r["org_id"], r["kind"], r["owner_id"])
                           for r in tx.execute("SELECT * FROM actors WHERE org_id=%s", (self.org,))}
            self.owner = self.actors["lin"]
            self.peer = self.actors["chen"]
            tx.execute("""INSERT INTO project_role_assignments (project_id,org_id,actor_id,role)
                          VALUES (%s,%s,%s,'reviewer')""", (self.project, self.org, self.peer.id))
            tx.execute("""UPDATE agent_configs SET tools=CASE
                        WHEN 'coordinator'=ANY(capabilities) THEN ARRAY['project_read']
                        WHEN 'testing'=ANY(capabilities) THEN ARRAY['project_read','run_checks']
                        ELSE ARRAY['project_read','propose_change'] END WHERE org_id=%s""", (self.org,))
        self.path = f"/projects/{self.project}"
        for name in ("lin", "chen", "guest"):
            assert case.login(name).status_code == 303

    def complete(self, call):
        from worklore.agents.ports import ModelResult
        self.calls.append(call)
        output = self.answers[call.role]
        if callable(output):
            output = output(call)
        return ModelResult(str(uuid4()), "offline", output, 12, simulated=True)

    def one(self, sql, args=()):
        with self.tx() as tx:
            return tx.execute(sql, args).fetchone()

    def get(self, path=None, user="lin"):
        return self.case.clients[user].get(path or self.path)

    def post(self, path, user="lin", version=1, **data):
        return self.case.post(user, path, **({"expected_version": version, "command_id": str(uuid4())} | data))

    def share(self, title="公开需求"):
        with self.tx() as tx:
            draft = tx.execute(
                """INSERT INTO private_drafts (org_id,owner_id,goal,checks,technical_agreement,private_note)
                   VALUES (%s,%s,%s,'','','PRIVATE-CANARY') RETURNING id""",
                (self.org, self.peer.id, title),
            ).fetchone()["id"]
            return tx.execute(
                """INSERT INTO project_shares (org_id,project_id,owner_id,source_draft_id,source_version,fields)
                   SELECT org_id,%s,owner_id,id,version,jsonb_build_object('goal',goal)
                   FROM private_drafts WHERE id=%s RETURNING id""", (self.project, draft)
            ).fetchone()["id"]

    def new(self):
        assert self.post(self.path + "/briefs", title="WL-128").status_code == 303
        self.brief = self.one("SELECT id FROM briefs ORDER BY created_at DESC")["id"]

    def propose(self, count=1, version=1):
        self.sources = [self.share(f"公开需求 {i}") for i in range(count)]
        response = self.post(f"/briefs/{self.brief}/propose", version=version,
                             shares=[str(i) for i in self.sources])
        assert response.status_code == 303, response.text
        self.draft = self.one("SELECT id FROM baseline_drafts ORDER BY created_at DESC")["id"]
        return f"/baselines/{self.draft}/confirm"

    def baseline(self):
        self.new()
        path = self.propose()
        response = self.post(path, version=2)
        assert response.status_code == 303, response.text
        return self.one("SELECT * FROM baselines WHERE brief_id=%s", (self.brief,))

    def plan_data(self):
        return {"nodes": [
            {"key": kind, "kind": kind, "depends_on": deps,
             "executor_id": str(self.actors[agent].id), "responsible_id": str(self.peer.id)}
            for kind, agent, deps in [
                ("implement", "engineering", []), ("prepare_checks", "testing", []),
                ("verify", "testing", ["implement", "prepare_checks"]), ("deliver", "coordinator", ["verify"]),
            ]
        ]}

    def plan(self, version=3):
        self.answers["plan"] = self.plan_data()
        response = self.post(f"/briefs/{self.brief}/plan", version=version,
                             coverage_owner=str(self.owner.id), reviewer=str(self.peer.id),
                             technical_owner=str(self.peer.id))
        assert response.status_code == 303, response.text
