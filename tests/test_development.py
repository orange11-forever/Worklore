import json
import os
from uuid import uuid4

import pytest

from tests.goal_case import confirmed
from tests.source_case import SourceCase
from tests.test_goal_dispatch import configure_work
from worklore import worker
from worklore.goals import planner
from worklore.goals.contracts import WriteRequest
from worklore.sources import catalog

IMAGE = "sha256:" + "1" * 64


def prepare(case, tmp_path, monkeypatch, *, profile=True, remote=False, external=False):
    s = SourceCase(case, tmp_path, monkeypatch)
    s.config["paths"].append("tests")
    (s.repo / "tests").mkdir()
    (s.repo / "tests/test_old.py").write_text("def test_old(): assert 1\n")
    s.git("add", "tests")
    s.git("commit", "-m", "existing tests")
    s.sha = s.git("rev-parse", "HEAD")
    settings = {"write": ["src"], "tests": ["tests"], "local": True}
    if profile:
        settings["profile"] = {
            "stack": "python312",
            "image": os.getenv("WORKLORE_TEST_PYTHON312") or IMAGE,
            "required": ["tests/test_old.py"],
        }
    if external:
        settings["codex"] = {
            "image": IMAGE,
            "version": "0.123.0",
            "network": "worklore-codex-test",
            "limit": 1,
            "timeout": 30,
        }
    if remote:
        remote(s, settings)
    s.config["development"] = settings
    s.cfg.write_text(json.dumps({"report": s.config}), encoding="utf8")
    s.register()
    with s.tx() as tx:
        v = catalog.approve(tx, WriteRequest(s.owner, uuid4(), 1), s.binding)
        catalog.enable(
            tx,
            WriteRequest(s.owner, uuid4(), v),
            s.binding,
            tuple(s.actors[a].id for a in ("lin", "chen", "coordinator", "engineering", "testing")),
        )
    s.refresh("github" if remote else "local", issue=9 if remote else None)
    configure_work(confirmed(case, source=s))
    s.plan_id = planner.propose(s.tx, s, s.plan_write, s.baseline_id)
    for _ in range(4):
        assert worker.run_once(s.tx, s)
    s.dev = s.goal_path + "/development"
    s.answers.update(
        develop={
            "reason": "更新名单",
            "risk": "检查分页",
            "edits": [
                {"path": "src/index.py", "text": "visible = 33\n"},
                {"path": "src/more.py", "text": "count = 1\n"},
            ],
        },
        regress={
            "reason": "验证公开人数",
            "risk": "仅覆盖数量",
            "edits": [
                {
                    "path": "tests/test_public.py",
                    "text": "from src.index import visible\ndef test_public(): assert visible == 33\n",
                }
            ],
            "coverage": [{"check": 1, "name": "test_public"}],
        },
    )
    s.start_fields = {
        "action": "start",
        "plan_id": str(s.plan_id),
        "engine": "codex" if external else "builtin",
        "developer": str(s.actors["engineering"].id),
        "tester": str(s.actors["testing"].id),
        "reviewer": str(s.peer.id),
        "branch": "worklore/test",
        "destination": "local" if not remote else "github",
    }
    return s


def job(s):
    return s.one("SELECT * FROM development_jobs WHERE plan_id=%s", (s.plan_id,))


def submit(s, user="lin", **data):
    row = job(s)
    data.setdefault("plan_id", str(s.plan_id))
    return s.post(s.dev, user, version=row["version"] if row else 1, **data)


def start(s):
    result = submit(s, **s.start_fields)
    assert result.status_code == 303, result.text
    assert job(s)["state"] == "develop"


def drain(s):
    for _ in range(14):
        if not worker.run_once(s.tx, s):
            return
    pytest.fail("worker loop did not stop")


def green(profile, files, paths, active):
    assert active() and "private.md" not in files and "src/.env" not in files
    if paths == ["tests/test_old.py"]:
        return {"status": "passed", "passed": ["test_old"], "failed": []}
    return {"status": "passed", "passed": ["test_public"], "failed": []}


def test_full_local_release_is_exact_and_authorized(case, tmp_path, monkeypatch):
    s = prepare(case, tmp_path, monkeypatch)
    if not os.getenv("WORKLORE_TEST_PYTHON312"):
        monkeypatch.setattr("worklore.development.checks.run", green)
    assert "隔离开发" in s.get(s.goal_path).text
    assert submit(s, **(s.start_fields | {"tester": s.start_fields["developer"]})).status_code >= 400
    assert submit(s, "chen", **s.start_fields).status_code == 403
    start(s)
    drain(s)
    row = job(s)
    assert row["state"] == "verified", row["reason"]
    assert s.one("select count(*) n from model_calls where role in ('develop','regress')")["n"] == 2
    assert "src/more.py" in s.get(s.goal_path).text
    assert "+visible = 33" in s.get(s.dev + "/patch").text
    assert s.get(s.dev + "/patch", "guest").status_code >= 400
    assert submit(s, action="request").status_code >= 400
    assert submit(s, action="request", coverage="yes").status_code == 303
    assert "审核开发交付" in s.get("/inbox", "chen").text
    assert submit(s, action="approve").status_code >= 400
    assert not s.git("branch", "--list", "worklore/test")
    assert submit(s, "chen", action="approve").status_code == 303
    drain(s)
    assert job(s)["state"] == "delivered"
    assert s.git("rev-parse", "worklore/test") == row["candidate"]
    assert s.git("show", "worklore/test:private.md") == "PRIVATE_CANARY"
    assert s.git("show", "worklore/test:tests/test_public.py").endswith("== 33")
    assert submit(s, "chen", action="approve").status_code >= 400


def test_cancel_inflight_and_no_duplicate_claim(case, tmp_path, monkeypatch):
    s = prepare(case, tmp_path, monkeypatch)
    start(s)
    output = s.answers["develop"]

    def cancel(call):
        assert not worker.run_once(s.tx, s)
        assert submit(s, action="cancel").status_code == 303
        return output

    s.answers["develop"] = cancel
    drain(s)
    row = job(s)
    assert row["state"] == "cancelled" and not row["running"] and not row["code"]
    assert s.one("select count(*) n from development_runs")["n"] == 1
    assert s.one("select reserved from goal_usage")["reserved"] == 0


def test_revoked_while_objects_are_written_cannot_publish_ref(case, tmp_path, monkeypatch):
    from worklore.development import tree

    s = prepare(case, tmp_path, monkeypatch)
    monkeypatch.setattr("worklore.development.checks.run", green)
    start(s)
    drain(s)
    assert submit(s, action="request", coverage="yes").status_code == 303
    assert submit(s, "chen", action="approve").status_code == 303
    original = tree.subprocess.run

    def intercept(args, *a, **kw):
        result = original(args, *a, **kw)
        if "hash-object" in args and "commit" in args:
            with s.tx() as tx:
                tx.execute(
                    "DELETE FROM project_role_assignments WHERE actor_id=%s AND role='reviewer'", (s.peer.id,)
                )
        return result

    monkeypatch.setattr(tree.subprocess, "run", intercept)
    drain(s)
    assert not s.git("branch", "--list", "worklore/test")
    assert job(s)["state"] == "blocked"


def test_approval_cannot_follow_a_changed_catalog(case, tmp_path, monkeypatch):
    s = prepare(case, tmp_path, monkeypatch)
    monkeypatch.setattr("worklore.development.checks.run", green)
    start(s)
    drain(s)
    assert submit(s, action="request", coverage="yes").status_code == 303
    assert submit(s, "chen", action="approve").status_code == 303
    s.config["development"]["write"] = ["."]
    s.cfg.write_text(json.dumps({"report": s.config}))
    drain(s)
    assert job(s)["state"] == "blocked"
    assert not s.git("branch", "--list", "worklore/test")
    assert s.get(s.dev + "/patch").status_code >= 400


def test_crashed_external_worker_is_stopped_without_redispatch(case, tmp_path, monkeypatch):
    from worklore.development import pipeline

    s = prepare(case, tmp_path, monkeypatch, external=True)
    start(s)
    with s.tx() as tx:
        _, _, operation, _, _ = pipeline._claim(tx)
        tx.execute("UPDATE development_jobs SET deadline=clock_timestamp()-interval '1 minute'")
    stopped = []
    monkeypatch.setattr(pipeline.execution, "stop", lambda op: stopped.append(op) or False)
    drain(s)
    assert stopped == [operation]
    assert job(s)["state"] == "blocked"
    assert s.one("SELECT outcome FROM development_runs")["outcome"] == "stop_unknown"
    assert not any(c.role == "develop" for c in s.calls)


@pytest.mark.parametrize(
    "stop", ["repair", "environment", "coverage", "owner", "reject", "revoked", "disabled", "preview", "codex"]
)
def test_failure_routing_preserves_limits(case, tmp_path, monkeypatch, stop):
    s = prepare(case, tmp_path, monkeypatch, profile=stop != "preview", external=stop == "codex")

    def verify(profile, files, paths, active):
        result = green(profile, files, paths, active)
        if stop == "repair" and "src/more.py" in files:
            return {"status": "failed", "failed": ["test_public"], "passed": []}
        if stop == "environment":
            return {"status": "unknown", "passed": [], "failed": []}
        return result

    monkeypatch.setattr("worklore.development.checks.run", verify)
    if stop == "repair":

        def bad(call):
            return {
                "reason": "数量",
                "risk": "分页",
                "edits": [{"path": "src/more.py", "text": str(len(s.calls))}],
            }

        s.answers["develop"] = bad
    if stop == "coverage":
        s.answers["regress"]["coverage"][0]["check"] = 2
    if stop == "owner":
        s.answers["develop"] = {"question": "应导出所有页吗？"}
    if stop == "disabled":

        def disable(call):
            with s.tx() as tx:
                tx.execute("UPDATE actors SET enabled=false WHERE id=%s", (s.actors["engineering"].id,))
            return {"reason": "x", "risk": "x", "edits": [{"path": "src/a.py", "text": "NO-LATE"}]}

        s.answers["develop"] = disable
    start(s)
    drain(s)
    if stop in ("reject", "revoked"):
        assert submit(s, action="request", coverage="yes").status_code == 303
        if stop == "reject":
            assert submit(s, "chen", action="reject").status_code == 303
        else:
            assert submit(s, "chen", action="approve").status_code == 303
            with s.tx() as tx:
                tx.execute(
                    "DELETE FROM project_role_assignments WHERE actor_id=%s AND role='reviewer'", (s.peer.id,)
                )
            drain(s)
            assert s.get(s.dev + "/patch", "chen").status_code >= 400
    row = job(s)
    assert row["state"] == {
        "repair": "exhausted",
        "reject": "rejected",
        "revoked": "blocked",
        "disabled": "blocked",
        "codex": "environment",
    }.get(stop, stop), row["reason"]
    assert not s.git("branch", "--list", "worklore/test")
    if stop == "repair":
        assert sum(c.role == "develop" for c in s.calls) == 3 and sum(c.role == "regress" for c in s.calls) == 1
    if stop == "codex":
        assert not any(c.role == "develop" for c in s.calls)
    if stop == "environment":
        assert "核对执行环境与测试配置" in s.get("/inbox").text
        assert "核对执行环境与测试配置" not in s.get("/inbox", "chen").text
    if stop == "preview":
        assert (
            "未验证" in s.get(s.goal_path).text
            and submit(s, action="request", coverage="yes").status_code >= 400
        )
