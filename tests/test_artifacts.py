from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException

from tests.workflow import Scenario

FIXTURES = Path(__file__).parent / "fixtures" / "wl128"


def code(name):
    return (FIXTURES / (name + ".mjs")).read_text(encoding="utf8")


class Pipeline(Scenario):
    def __init__(self, case, monkeypatch, tmp_path, version="fixed"):
        super().__init__(case)
        monkeypatch.setenv("WORKLORE_OBJECTS", str(tmp_path / "objects"))
        self.base = self.baseline()
        self.plan()
        self.answers["implement"] = lambda c: {"path": "filter.mjs", "source": code(version)}
        self.answers["prepare_checks"] = {
            "path": "tests/owner.test.mjs", "source": code("owner.test"),
            "mapping": {k: {"test": k, "check": i} for i,k in enumerate(
                ("owner", "unassigned", "combined", "clear_owner"), 1)},
        }
        self.answers["verify"] = {"explanation": "无需修改，建议通过", "steps": "选进行中，选陈舟，再清除负责人"}
        self.answers["notes"] = {"summary": "新增负责人筛选和回归用例。保留状态筛选。"}

    def task(self, kind):
        return self.one("SELECT * FROM tasks WHERE baseline_id=%s AND kind=%s", (self.base["id"], kind))

    def execute(self, kind):
        from worklore.tasks.handoff import claim, offer
        from worklore.verification.pipeline import execute
        task = self.task(kind)
        agent = next(a for a in self.actors.values() if a.id == task["executor_id"])
        with self.tx() as tx:
            handoff = offer(tx, task["id"], agent.id, [self.base["id"]])
            lease = claim(tx, handoff.id, agent)
        assert lease, task
        execute(self.tx, self, lease)
        return self.task(kind)

    def coverage(self):
        suite = self.task("prepare_checks")["output_id"]
        assert suite
        return f"/coverage/{suite}"

    def approve_coverage(self):
        path = self.coverage()
        page = self.get(path)
        assert page.status_code == 200, page.text
        proof = page.text.split('name="fingerprint" value="')[1].split('"')[0]
        assert self.post(path + "/confirm", "chen",fingerprint=proof).status_code == 403
        assert self.post(path + "/confirm",fingerprint=proof).status_code == 303

    def prepare(self):
        from worklore.worker import run_once
        assert run_once(self.tx, self)
        assert run_once(self.tx, self)
        assert not run_once(self.tx, self)
        self.approve_coverage()


@pytest.mark.parametrize("first", ["implement", "prepare_checks"])
def test_separate_authorship(case, monkeypatch, tmp_path, first):
    s = Pipeline(case, monkeypatch, tmp_path)
    other = "prepare_checks" if first == "implement" else "implement"
    assert s.execute(first)["state"] == "done"
    assert s.task("verify")["state"] == "waiting"
    assert s.execute(other)["state"] == "done"
    assert s.task("verify")["state"] == "waiting"
    assert s.get(s.coverage(), "guest").status_code == 404
    s.approve_coverage()
    assert s.task("verify")["state"] in ("ready", "offered")
    assert s.one("SELECT count(*) n FROM snapshots")["n"] == 1
    from worklore.verification.artifacts import verify_inputs
    with s.tx() as tx, pytest.raises(HTTPException) as exc:
        verify_inputs(tx, s.task("verify"), s.actors["engineering"].id)
    assert exc.value.status_code == 403


def test_exact_tree(case, monkeypatch, tmp_path):
    from worklore.verification.artifacts import assemble
    from worklore.verification.repository import git
    s = Pipeline(case, monkeypatch, tmp_path)
    s.prepare()
    row = s.one("SELECT * FROM snapshots")
    with s.tx() as tx:
        snap = assemble(tx, row["patch_id"], row["suite_id"], row["base_sha"])
        assert snap.id == row["id"]
        with pytest.raises(HTTPException):
            assemble(tx, row["patch_id"], row["suite_id"], "0"*40)
    paths = git(s.project, "diff", "--name-only", snap.base_sha, snap.commit_sha).splitlines()
    assert set(paths) == {"filter.mjs", "tests/owner.test.mjs"}
    assert git(s.project, "remote") == ""


@pytest.mark.parametrize("kind,path", [("implement","tests/owner.test.mjs"), ("prepare_checks","filter.mjs"),
                                       ("implement","../filter.mjs")])
def test_out_of_scope_response_is_blocked(case, monkeypatch, tmp_path, kind, path):
    s = Pipeline(case, monkeypatch, tmp_path)
    s.answers[kind] = {"path": path, "source": "bad"}
    assert s.execute(kind)["state"] == "blocked"
    assert not s.one("SELECT id FROM artifacts")


def test_mapping_or_reassignment_invalidates_coverage(case, monkeypatch, tmp_path):
    from worklore.verification.artifacts import coverage_valid
    s = Pipeline(case, monkeypatch, tmp_path)
    s.prepare()
    suite_id = s.task("prepare_checks")["output_id"]
    with s.tx() as tx:
        assert coverage_valid(tx, suite_id)
        tx.execute("UPDATE artifacts SET mapping='{}' WHERE id=%s", (suite_id,))
        assert not coverage_valid(tx, suite_id)
        tx.rollback()
        tx.execute("UPDATE workflow_assignments SET coverage_owner=%s", (s.peer.id,))
        assert not coverage_valid(tx, suite_id)
        assert not coverage_valid(tx, uuid4())


def test_ready_while_paused_requires_explicit_resume(case, monkeypatch, tmp_path):
    s = Pipeline(case, monkeypatch, tmp_path)
    verify = s.task("verify")
    control = f"/tasks/{verify['id']}/control"
    assert s.post(control, action="pause", reason="稍后验证").status_code == 303
    s.prepare()
    assert s.task("verify")["state"] == "paused"
    assert s.post(control, version=s.task("verify")["version"], action="resume", reason="开始").status_code == 303
    assert s.task("verify")["state"] == "offered"


def test_each_baseline_item_needs_a_distinct_test(case, monkeypatch, tmp_path):
    s = Pipeline(case, monkeypatch, tmp_path)
    s.answers["prepare_checks"]["mapping"]["owner"]["check"] = 2
    assert s.execute("prepare_checks")["state"] == "blocked"
    assert not s.one("SELECT * FROM artifacts")
