import json
from uuid import uuid4

import pytest

from tests.test_approval import ReviewCase
from tests.test_personal import PersonalCase
from tests.workflow import Scenario


def test_simulated_evidence(case, fresh_dsn, monkeypatch, tmp_path):
    from worklore.pilot.evidence import collect, export

    monkeypatch.chdir(tmp_path)
    s = Scenario(case)
    baseline = s.baseline()["id"]
    s.plan()
    with s.tx() as tx:
        tx.execute("UPDATE model_calls SET model='PRIVATE-CANARY',call_id='PRIVATE-CANARY'")
        tx.execute("UPDATE tasks SET executor_id=%s WHERE kind='implement'", (s.actors["testing"].id,))
    report = collect(s.project, baseline, dsn=fresh_dsn)
    assert not report.live_eligible and report.mode == "rehearsal"
    assert report.metrics["manual_relays"] is None
    assert report.metrics["pr_count"] == 0 and report.metrics["approval_attempts"] == 0
    assert {s.actors["engineering"].id, s.actors["testing"].id} <= {
        p.actor_id for p in report.participants if p.role == "engineering"
    }
    path = export(baseline, dsn=fresh_dsn)
    assert path.resolve() == tmp_path / "var" / "evidence" / str(baseline) / "summary.json"
    text = path.read_text(encoding="utf-8")
    assert "PRIVATE-CANARY" not in text and "公开需求" not in text
    assert json.loads(text)["mode"] == "rehearsal"
    with pytest.raises(ValueError):
        collect(uuid4(), baseline, dsn=fresh_dsn)
    with pytest.raises(ValueError):
        export("../escape", dsn=fresh_dsn)


def test_assistant_must_have_produced_the_shared_version(case, fresh_dsn):
    from worklore.pilot.evidence import collect

    personal = PersonalCase(case)
    generated = personal.run(personal.grant()).headers["location"]
    preview = case.clients["lin"].get(generated).text.split('id="share-preview"', 1)[1].split("</section>", 1)[0]
    form = {key:preview.split(f'name="{key}" value="',1)[1].split('"',1)[0]
            for key in ("preview_token","command_id","draft_id")}
    assert personal.post("lin", "/shares", project_id=personal.project, fields=["goal"], **form).status_code == 303
    s = Scenario(case)
    share = s.one("SELECT id FROM project_shares")["id"]
    s.share = lambda title: share
    baseline = s.baseline()["id"]

    def assistant():
        report = collect(s.project, baseline, dsn=fresh_dsn)
        assert personal.canary not in report.model_dump_json()
        return next(c for c in report.calls if c.role == "personal")

    assert assistant().output_id == share
    with s.tx() as tx:
        tx.execute("UPDATE project_shares SET source_version=2")
    assert assistant().output_id is None


@pytest.mark.usefixtures("runner_image")
def test_exported_report_requires_unchanged_artifacts(case, fresh_dsn, monkeypatch, tmp_path):
    from tests.fakes.repository import LocalRepository
    from worklore.delivery.service import deliver
    from worklore.pilot.evidence import collect

    s = ReviewCase(case, monkeypatch, tmp_path)
    s.verify()
    scope = s.approve()
    deliver(scope.decision_id, transaction=s.tx, repository=LocalRepository(scope, tmp_path))
    report = collect(s.project, s.base["id"], dsn=fresh_dsn)
    assert report.metrics["approval_attempts"] == 1
    assert report.metrics["approval_wait_ms"] >= 0
    assert report.reports[0].passed == 4 and report.reports[0].valid
    assert report.receipts[0].approved and report.receipts[0].simulated and not report.live_eligible
    assert all(c.output_id for c in report.calls)
    with s.tx() as tx:
        tx.execute("UPDATE artifacts SET source='PRIVATE-CANARY' WHERE kind='implement'")
    report = collect(s.project, s.base["id"], dsn=fresh_dsn)
    assert not report.reports[0].valid
    assert "PRIVATE-CANARY" not in report.model_dump_json()


@pytest.mark.usefixtures("runner_image")
def test_isolated_repair_links_the_failed_report_without_delivery(case, fresh_dsn, monkeypatch, tmp_path):
    from tests.test_artifacts import FIXTURES, Pipeline, code
    from worklore.delivery.github import GitHub
    from worklore.delivery.service import import_base
    from worklore.pilot.evidence import collect
    from worklore.worker import run_once

    s = Pipeline(case, monkeypatch, tmp_path, "faulty")
    repository = GitHub(s.org, s.project, "test/board", "test")
    import_base(repository, transaction=s.tx, rework=FIXTURES / "faulty.mjs")
    s.prepare()
    assert run_once(s.tx, s)
    s.answers["implement"] = {"path": "filter.mjs", "source": code("fixed")}
    assert run_once(s.tx, s) and run_once(s.tx, s)
    bundle = collect(s.project, s.base["id"], dsn=fresh_dsn)
    first, second = bundle.reports
    assert first.known_defect and first.valid and first.passed == 3
    assert second.repaired_from == first.id and second.valid and second.passed == 4
    assert not bundle.receipts and not bundle.live_eligible


@pytest.mark.usefixtures("runner_image")
def test_reuse_requires_mapping_to_the_adopted_check(case, fresh_dsn, monkeypatch, tmp_path):
    from tests.test_knowledge import KnowledgeCase
    from worklore.pilot.evidence import collect
    from worklore.worker import run_once

    s = KnowledgeCase(case, monkeypatch, tmp_path)
    source = s.base["id"]
    assert s.curate("accept").status_code == 303
    revision, = s.new_recommendations()
    ids = [str(revision["id"])]
    version = s.one("SELECT version FROM projects WHERE id=%s", (s.project,))["version"]
    assert s.post(s.path + "/briefs", version=version, title="复查状态与负责人联动", category="列表筛选").status_code == 303
    s.brief = s.one("SELECT id FROM briefs ORDER BY created_at DESC")["id"]
    s.answers["baseline"]["checks"] = ["指定负责人", "未分配", "组合条件"]
    assert s.post(s.propose(), version=2, knowledge_ids=ids, knowledge_seen=ids).status_code == 303
    s.base = s.one("SELECT * FROM baselines WHERE brief_id=%s", (s.brief,))
    s.plan()
    s.prepare()
    assert run_once(s.tx, s)
    report = collect(s.project, source, dsn=fresh_dsn)
    assert report.reuse[0].adopted and report.reuse[0].verified
    assert not report.reuse[0].live
    with s.tx() as tx:
        tx.execute("""UPDATE baselines SET knowledge_decisions=jsonb_set(
                   knowledge_decisions,'{0,check_number}','2') WHERE id=%s""", (s.base["id"],))
    changed = collect(s.project, source, dsn=fresh_dsn)
    assert not changed.reuse[0].verified
