"""Rehearse WL-128 from empty accounts through a scoped local delivery."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Barrier, Event
from uuid import UUID, uuid4

import pytest
from playwright.sync_api import expect

from tests.test_artifacts import FIXTURES, code
from worklore.agents.ports import ModelResult
from worklore.verification import runner
from worklore.worker import run_once

from .conftest import serve
from .test_onboarding import signup
from .test_team_onboarding import (
    assign,
    create_org,
    invite,
    new_project,
    submit_and_return,
)


class RehearsalModel:
    simulated = True

    def __init__(self, scenario):
        self.scenario = scenario
        self.authoring_started = Event()
        self.parallel_authors = Barrier(2, timeout=15)

    def complete(self, call):
        self.assert_private_scope(call)
        output = self.answer(call)
        return ModelResult(str(uuid4()), "wl128-fixed", output, 3, {"total_tokens": 20}, simulated=True)

    def assert_private_scope(self, call):
        for marker in self.scenario["private_markers"].values():
            assert marker not in json.dumps(call.inputs, ensure_ascii=False, default=str)

    def answer(self, call):
        if call.role == "personal":
            assert set(call.inputs) in ({"goal"}, {"technical_agreement"})
            return call.inputs
        if call.role == "baseline":
            if call.inputs["shares"] == [{"goal": self.scenario["follow_up"]}]:
                return {"goal": self.scenario["follow_up"], "checks": ["指定标签", "无标签任务", "组合筛选"]}
            assert len(call.inputs["shares"]) == 2
            assert {"goal": self.scenario["goal"]} in call.inputs["shares"]
            assert {"technical_agreement": self.scenario["technical_agreement"]} in call.inputs["shares"]
            return {"goal": self.scenario["goal"], "checks": self.scenario["checks"]}
        if call.role == "plan":
            return {"nodes": [
                {
                    "key": kind,
                    "kind": kind,
                    "depends_on": depends_on,
                    "executor_id": call.inputs["executor_ids"][kind][0],
                    "responsible_id": self.technical_actor,
                }
                for kind, depends_on in (
                    ("implement", []),
                    ("prepare_checks", []),
                    ("verify", ["implement", "prepare_checks"]),
                    ("deliver", ["verify"]),
                )
            ]}
        if call.role in ("implement", "prepare_checks") and not call.inputs.get("failure"):
            self.authoring_started.set()
            self.parallel_authors.wait()
        if call.role == "implement":
            fix = call.inputs.get("failure")
            if fix:
                assert fix["results"]["clear_owner"]["failure"]["actual"]["ids"] == ["T1", "T2", "T3", "T4", "T5"]
            return {"path": "filter.mjs", "source": code("fixed" if fix else "faulty")}
        if call.role == "prepare_checks":
            return {
                "path": "tests/owner.test.mjs",
                "source": code("owner.test"),
                "mapping": {
                    name: {"test": name, "check": number}
                    for number, name in enumerate(("owner", "unassigned", "combined", "clear_owner"), 1)
                },
            }
        if call.role == "verify":
            return {"explanation": "独立检查记录了筛选结果。", "steps": self.scenario["review_updated_notes"]}
        assert call.role == "notes", call.role
        if call.inputs["feedback"]:
            assert call.inputs["feedback"] == self.scenario["review_return_reason"]
            return {"summary": self.scenario["review_updated_notes"]}
        return {"summary": "新增负责人筛选和回归用例。"}


def submit(page, button):
    with (
        page.expect_response(lambda response: response.request.method == "POST") as pending,
        page.expect_event("framenavigated", predicate=lambda frame: frame == page.main_frame),
    ):
        button.click()
    response = pending.value
    assert response.status == 303, (response.url, response.status, response.text())
    page.wait_for_load_state()


def switch_org(page, org_id):
    page.locator("[data-org-switcher]").click()
    page.locator(f'.wl-org-option[value="{org_id}"]').click()
    expect(page.locator("body")).to_have_attribute("data-org-id", org_id)
    page.wait_for_url("**/inbox")


def configure_agents(owner, project):
    agents = (
        ("coordinator", "项目协调智能体", ("project_read",)),
        ("engineering", "研发智能体", ("project_read", "propose_change")),
        ("testing", "测试智能体", ("project_read", "run_checks")),
    )
    owner.goto("/org/agents")
    for capability, name, tools in agents:
        form = owner.locator('form[action="/org/agents"]')
        form.locator('[name="display_name"]').fill(name)
        form.locator('[name="model_alias"]').select_option("fast")
        form.locator(f'[name="capabilities"][value="{capability}"]').check()
        for tool in tools:
            form.locator(f'[name="tools"][value="{tool}"]').check()
        submit_and_return(owner, form.get_by_role("button", name="新建智能体"))
        expect(owner.locator("[data-agent-id]", has_text=name)).to_be_visible()
    owner.goto(project + "/agents")
    for capability, name, _ in agents:
        row = owner.locator("[data-agent-id]", has_text=name)
        checkbox = row.locator(f'[name="capabilities"][value="{capability}"]')
        checkbox.check()
        submit_and_return(owner, row.get_by_role("button", name="保存分配"))
        expect(checkbox).to_be_checked()


def share_draft(page, peer, project_id, *, goal, marker, technical_agreement=None):
    page.goto("/private")
    form = page.locator('form[action="/drafts"]')
    form.locator("#draft-goal").fill(goal)
    form.locator("#draft-note").fill(marker)
    field = "goal"
    if technical_agreement:
        form.locator('[name="technical_agreement"]').fill(technical_agreement)
        field = "technical_agreement"
    submit(page, form.get_by_role("button"))
    expect(page.locator("#draft-title")).to_be_visible()
    assert peer.request.get(page.url).status == 404

    page.locator("#grant-project").select_option(str(project_id))
    grant = page.locator('form[action="/grants"]')
    grant.locator(f'[name="fields"][value="{field}"]').check()
    submit_and_return(page, grant.get_by_role("button"))
    submit(page, page.get_by_role("button", name="请助理起草", exact=True))
    expect(page.locator("#share-preview")).to_be_visible()
    expect(page.locator("#share-preview")).to_contain_text(technical_agreement or goal)
    expect(page.locator("#share-preview")).not_to_contain_text(marker)
    submit(page, page.get_by_role("button", name="确认发布"))
    expect(page.locator('section[aria-labelledby="shares-title"]')).to_contain_text(technical_agreement or goal)


def propose_brief(owner, project, title, category, share_texts):
    owner.goto(project)
    owner.locator("#brief-title").fill(title)
    owner.locator('form[action$="/briefs"] [name="category"]').fill(category)
    submit(owner, owner.get_by_role("button", name="创建需求", exact=True))
    section = owner.locator("section[id^=brief-]").filter(has=owner.get_by_role("heading", name=title, exact=True))
    expect(section).to_be_visible()
    for text in share_texts:
        section.get_by_role("checkbox", name=text, exact=False).check()
    submit(owner, section.get_by_role("button", name="整理基线"))
    expect(section.get_by_role("heading", name="待确认基线")).to_be_visible()
    return section


class Rehearsal:
    def __init__(self, app, model, scenario):
        self.model = model
        self.scenario = scenario
        self.transaction = app.state.transaction

    def rows(self, statement, args=()):
        with self.transaction() as tx:
            return tx.execute(statement, args).fetchall()

    def task(self, kind):
        task, = self.rows("SELECT * FROM tasks WHERE baseline_id=%s AND kind=%s", (self.baseline, kind))
        return task

    def step_worker(self):
        assert run_once(self.transaction, self.model)

    def confirm_baseline(self, owner, section, title):
        submit(owner, section.get_by_role("button", name="确认基线", exact=True))
        expect(section.get_by_role("heading", name="基线 V1", exact=True)).to_be_visible()
        row, = self.rows(
            "SELECT b.* FROM baselines b JOIN briefs f ON f.id=b.brief_id WHERE b.project_id=%s AND f.title=%s",
            (self.project, title),
        )
        return row

    def parallel_implementation(self, owner):
        implement = self.task("implement")
        prepare = self.task("prepare_checks")
        assert implement["state"] == prepare["state"] == "ready"
        assert implement["executor_id"] != prepare["executor_id"]
        assert self.task("verify")["state"] == "waiting"
        with ThreadPoolExecutor(max_workers=1) as worker:
            first = worker.submit(self.step_worker)
            assert self.model.authoring_started.wait(15)
            self.step_worker()
            first.result(timeout=30)
        assert self.task("implement")["state"] == self.task("prepare_checks")["state"] == "done"
        assert self.task("verify")["state"] == "waiting"
        assert not run_once(self.transaction, self.model)
        owner.goto("/inbox")
        owner.get_by_role("link", name="WL-128 · 确认用例覆盖").click()
        submit(owner, owner.get_by_role("button", name="确认用例覆盖", exact=True))
        expect(owner.get_by_text("已确认用例覆盖。实现就绪后将执行独立验证。")).to_be_visible()

    def verify_and_repair(self, owner, technical):
        self.step_worker()
        path = f"/tasks/{self.task('verify')['id']}"
        technical.goto(path)
        expect(technical.get_by_role("heading", name="R1 · 3/4 通过")).to_be_visible()
        expect(technical.get_by_text("清除单项 · 失败", exact=True)).to_be_visible()
        assert self.task("implement")["repair_count"] == 1
        assert self.task("deliver")["state"] == "waiting"
        expect(technical.get_by_role("button", name="发起审核", exact=True)).to_have_count(0)

        self.step_worker()
        self.step_worker()
        assert not run_once(self.transaction, self.model)
        owner.goto(path)
        for name in ("R1 · 3/4 通过", "R2 · 4/4 通过"):
            expect(owner.get_by_role("heading", name=name)).to_be_visible()
        reports = self.rows(
            "SELECT round,image_id,command_digest FROM verification_reports WHERE baseline_id=%s ORDER BY round",
            (self.baseline,),
        )
        assert len({(report["image_id"], report["command_digest"]) for report in reports}) == 1, reports

    def review(self, owner, reviewer):
        submit(owner, owner.get_by_role("button", name="发起审核", exact=True))
        owner.wait_for_url("**/reviews/*")
        first = owner.url
        reviewer.goto("/inbox")
        reviewer.get_by_role("link", name="WL-128 · 审核交付").click()
        expect(reviewer).to_have_url(first)
        expect(owner.get_by_role("button", name="批准", exact=True)).to_have_count(0)
        expect(reviewer.locator("main")).to_contain_text("4/4")
        reviewer.get_by_label("退回或拒绝的原因").fill(self.scenario["review_return_reason"])
        submit(reviewer, reviewer.get_by_role("button", name="退回", exact=True))
        expect(reviewer.get_by_text("已退回", exact=True)).to_be_visible()
        assert self.task("deliver")["state"] == "waiting"
        owner.goto(f"/tasks/{self.task('deliver')['id']}")
        expect(owner.locator("main")).to_contain_text(self.scenario["review_return_reason"])
        submit(owner, owner.get_by_role("button", name="重新申请审核", exact=True))
        owner.wait_for_url("**/reviews/*")
        assert owner.url != first
        reviewer.goto("/inbox")
        reviewer.get_by_role("link", name="WL-128 · 审核交付").click()
        expect(reviewer).to_have_url(owner.url)
        expect(reviewer.locator("main")).to_contain_text(self.scenario["review_updated_notes"])
        checks = reviewer.get_by_role("checkbox")
        expect(checks).to_have_count(4)
        for check in checks.all():
            check.check()
        reviewer.get_by_role("button", name="批准", exact=True).click()
        expect(reviewer.get_by_role("dialog", name="确认批准")).to_be_visible()
        submit(reviewer, reviewer.get_by_role("button", name="确认批准", exact=True))
        expect(reviewer.get_by_text("已批准，待交付", exact=True)).to_be_visible()
        decision, = self.rows("SELECT id, reviewer_id FROM review_decisions WHERE decision='approve'")
        assert str(decision["reviewer_id"]) == reviewer.locator("body").get_attribute("data-actor-id")
        return decision["id"]

    def deliver(self, decision, tmp_path):
        from tests.fakes.repository import LocalRepository
        from worklore.delivery.service import authorized_scope, deliver

        with self.transaction() as tx:
            scope = authorized_scope(tx, decision)
        repository = LocalRepository(scope, tmp_path / "repository")
        receipt = deliver(decision, transaction=self.transaction, repository=repository)
        assert receipt.status == "delivered" and receipt.pr_number == 1
        assert deliver(decision, transaction=self.transaction, repository=repository).id == receipt.id
        assert repository.writes == ["push", "create_pr"]
        assert repository.read_base() == scope.base_sha
        assert repository.read_head(scope.work_branch) == scope.commit_sha
        return receipt

    def approval_attempts(self):
        return len(self.rows("SELECT id FROM review_decisions"))

    def pr_count(self):
        response, = self.rows("SELECT count(*) n FROM deliveries WHERE status='delivered' AND pr_number IS NOT NULL")
        return response["n"]

    def reuse(self, owner, successor):
        project = f"/projects/{self.project}"
        owner.goto(project + "/knowledge")
        submit(owner, owner.get_by_role("button", name="收录", exact=True))
        successor_id = successor.locator("body").get_attribute("data-actor-id")
        assign(owner, project, successor_id, "owner")
        title = self.scenario["follow_up"]
        share_draft(successor, owner, self.project, goal=title, marker=self.scenario["private_markers"]["follow_up"])
        section = propose_brief(successor, project, title, self.scenario["category"], [title])
        section.locator('[name="knowledge_ids"]').check()
        follow_up = self.confirm_baseline(successor, section, title)
        assert follow_up["goal"] == title
        assert str(follow_up["confirmed_by"]) == successor_id
        assert follow_up["id"] != self.baseline
        return follow_up["knowledge_decisions"]

    def export(self, tmp_path):
        dsn = self.transaction.args[0]
        env = {**os.environ, "WORKLORE_DATABASE_URL": dsn, "PYTHONIOENCODING": "utf-8"}
        env.pop("WORKLORE_PILOT_RECORD", None)
        env.pop("WORKLORE_PILOT_SIGNING_KEY", None)
        result = subprocess.run(
            [sys.executable, "-c", "from worklore.cli import main; main()", "evidence", "--scenario", str(self.baseline)],
            env=env,
            cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
        )
        assert result.returncode == 0, result.stderr
        return (tmp_path / "var" / "evidence" / str(self.baseline) / "summary.json").read_text(encoding="utf-8")


@pytest.mark.usefixtures("runner_image")
@pytest.mark.parametrize("fresh_workspace", ["empty"], indirect=True)
@pytest.mark.parametrize("members", [3, 2], ids=["three-accounts", "two-accounts"])
def test_team_rehearsal_without_seed(fresh_workspace, browser, monkeypatch, tmp_path, members):
    scenario = json.loads((FIXTURES / "scenario.json").read_text(encoding="utf-8"))
    model = RehearsalModel(scenario)
    fresh_workspace.state.model = model
    monkeypatch.setenv("WORKLORE_OBJECTS", str(tmp_path / "objects"))
    # Pin both rounds to the image built by the fixture even if another test process rebuilds the tag.
    image_id = subprocess.check_output(
        ["docker", "image", "inspect", runner.IMAGE, "--format", "{{.Id}}"], text=True, timeout=10,
    ).strip()
    monkeypatch.setattr(runner, "IMAGE", image_id)
    case = Rehearsal(fresh_workspace, model, scenario)
    assert case.rows("SELECT id FROM accounts") == []
    assert case.rows("SELECT id FROM organizations") == []

    with serve(fresh_workspace) as url, ExitStack() as browsers:
        sessions = []
        for person in list(scenario["people"].values())[:members]:
            page = browser.new_page(base_url=url, viewport={"width": 1280, "height": 860})
            browsers.callback(page.close)
            page.set_default_timeout(7000)
            signup(page, url, person["login"], person["name"])
            sessions.append(page)
        owner, technical = sessions[:2]
        reviewer = sessions[-1]
        org_id = create_org(owner, scenario["organization"])
        owner_actor = owner.locator("body").get_attribute("data-actor-id")
        technical_actor = invite(owner, technical, scenario["people"]["technical"]["login"])
        reviewer_actor = (
            invite(owner, reviewer, scenario["people"]["reviewer"]["login"]) if members == 3 else technical_actor
        )
        assert len({owner_actor, technical_actor, reviewer_actor}) == members
        project = new_project(owner, scenario["project"])
        case.project = UUID(project.split("/")[-1])

        other_org = create_org(technical, scenario["other_organization"])
        assert other_org != org_id
        new_project(technical, "研究记录")
        assert technical.request.get(project).status == 404
        switch_org(technical, org_id)
        assign(owner, project, technical_actor, "technical")
        assign(owner, project, reviewer_actor, "reviewer")
        configure_agents(owner, project)

        share_draft(owner, technical, case.project, goal=scenario["goal"], marker=scenario["private_markers"]["owner"])
        share_draft(
            technical, owner, case.project, goal="测试约定", marker=scenario["private_markers"]["technical"],
            technical_agreement=scenario["technical_agreement"],
        )
        section = propose_brief(owner, project, scenario["brief"], scenario["category"],
                                [scenario["goal"], scenario["technical_agreement"]])
        baseline = case.confirm_baseline(owner, section, scenario["brief"])
        assert baseline["version"] == 1 and len(baseline["source_ids"]) == 2
        case.baseline = baseline["id"]
        model.technical_actor = technical_actor
        for field, actor in (("coverage_owner", owner_actor), ("technical_owner", technical_actor),
                             ("reviewer", reviewer_actor)):
            section.locator(f'[name="{field}"]').select_option(actor)
        submit(owner, section.get_by_role("button", name="请协调智能体分工"))
        case.parallel_implementation(owner)
        case.verify_and_repair(owner, technical)
        decision = case.review(owner, reviewer)
        assert case.approval_attempts() == 2
        assert case.pr_count() == 0
        receipt = case.deliver(decision, tmp_path)
        assert case.pr_count() == 1
        path = f"/deliveries/{receipt.id}"
        delivery_task = f"/tasks/{case.task('deliver')['id']}"
        technical.goto(delivery_task)
        technical.locator(f'main a[href="{path}"]').click()
        expect(technical).to_have_url(path)
        expect(technical.locator("main")).to_contain_text("演练交付")
        expect(technical.locator("main")).to_contain_text("PR #1")

        knowledge_decisions = case.reuse(owner, technical)
        adopted, = knowledge_decisions
        assert (adopted["decision"], adopted["source_brief_title"], adopted["source_baseline_id"]) == (
            "adopt", "WL-128", str(case.baseline),
        )
        switch_org(technical, other_org)
        other_org_receipts = technical.locator('a[href^="/deliveries/"]').all()
        assert other_org_receipts == []
        assert technical.request.get(path).status == 404
        assert technical.request.get(delivery_task).status == 404

        exported = case.export(tmp_path)
        evidence = json.loads(exported)
        assert evidence["mode"] == "rehearsal"
        assert not evidence["live_eligible"]
        metrics = evidence["metrics"]
        assert metrics["pr_count"] == 1
        assert metrics["approval_attempts"] == 2
        assert metrics["rework_rounds"] == 1
        assert metrics["manual_relays"] is None
        assert metrics["delivery_ms"] >= metrics["approval_wait_ms"] >= 0
        assert metrics["model_calls"] == 11 and metrics["tokens"] == 220
        assert metrics["adoptions"] == 1
        assert len({call["actor_id"] for call in evidence["calls"]}) == 5
        assert all(call["simulated"] and call["output_id"] for call in evidence["calls"])
        for marker in scenario["private_markers"].values():
            assert marker not in exported
