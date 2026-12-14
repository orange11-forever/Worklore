import json
from uuid import uuid4

import pytest


@pytest.fixture
def pair():
    from worklore.pilot.evidence import (
        Call,
        EvidenceBundle,
        Member,
        Observation,
        Receipt,
        Report,
        Reuse,
    )

    org, project = uuid4(), uuid4()
    roster = [Member(actor_id=uuid4(), role=role)
              for role in ("personal", "personal", "coordinator", "engineering", "testing")]

    def make(rework):
        calls, reports = [], []
        scenario = uuid4()
        tasks = {}

        def call(agent, role):
            output = uuid4()
            calls.append(Call(log_id=uuid4(), task_id=tasks.setdefault((agent, role), uuid4()),
                              actor_id=roster[agent].actor_id, role=role, alias="default",
                              model="d"*64, call_id=uuid4().hex*2, elapsed_ms=30, tokens=45,
                              inputs=["a"*64], output_id=output, simulated=False, completed=True))
            return output

        call(0, "personal")
        call(1, "personal")
        call(2, "baseline")
        call(2, "plan")
        suite = call(4, "prepare_checks")
        for n in range(1 + rework):
            defective = rework and n == 0
            reports.append(Report(id=call(4, "verify"), patch_id=call(3, "implement"), suite_id=suite,
                                  passed=3 if defective else 4, tests_passed=not defective,
                                  valid=True, known_defect=defective, commit_sha=str(n+1)*40,
                                  repaired_from=reports[0].id if n else None))
        if rework:
            receipts = []
            reuse = [Reuse(baseline_id=uuid4(), failed_id=reports[0].id, passed_id=reports[1].id,
                           adopted=True, verified=True, live=True, call_ids=[uuid4().hex*2 for _ in range(5)])]
        else:
            receipts = [Receipt(id=uuid4(), report_id=reports[0].id, notes_id=call(2, "notes"),
                                pr_number=42, approved=True, simulated=False)]
            reuse = []
        return EvidenceBundle(org_id=org, project_id=project, scenario_id=scenario, brief_id=uuid4(),
                              observation=Observation(roster=roster, manual_substitution=False),
                              participants=roster.copy(), calls=calls, reports=reports, receipts=receipts,
                              reuse=reuse, events=[], metrics={})

    return make(False), make(True)


def test_five_roles_share_one_model_and_standard_can_pass_first_time(pair):
    from worklore.pilot.preflight import evaluate

    assert evaluate(*pair).status == "passed"


def test_one_mock_disqualifies_pilot(pair):
    from worklore.pilot.preflight import evaluate

    next(c for c in pair[0].calls if c.role == "verify").simulated = True
    assert evaluate(*pair).status == "failed"


@pytest.mark.parametrize("index", [0, 1])
def test_followup_cannot_borrow_call_from_either_scenario(pair, index):
    from worklore.pilot.preflight import evaluate

    pair[1].reuse[0].call_ids[0] = pair[index].calls[0].call_id
    assert evaluate(*pair).status == "failed"


@pytest.mark.parametrize("fault", [
    "extra_actor", "missing_frozen_actor", "missing_input", "duplicate_call", "no_output", "wrong_patch",
    "manual", "other_project", "no_repair", "unverified_reuse", "mock_reuse", "no_pr", "second_pr", "mock_pr", "no_approval",
])
def test_insufficient_or_contradictory_records(pair, fault):
    from worklore.pilot.evidence import Member
    from worklore.pilot.preflight import evaluate

    standard, rework = pair
    match fault:
        case "extra_actor":
            rework.participants.append(Member(actor_id=uuid4(), role="testing"))
        case "missing_frozen_actor":
            standard.observation.roster[-1] = Member(actor_id=uuid4(), role="testing")
        case "missing_input":
            standard.calls[0].inputs = []
        case "duplicate_call":
            standard.calls[0].call_id = standard.calls[1].call_id
        case "no_output":
            standard.calls[0].output_id = None
        case "wrong_patch":
            rework.reports[-1].patch_id = uuid4()
        case "manual":
            standard.observation.manual_substitution = True
        case "other_project":
            rework.project_id = uuid4()
        case "no_repair":
            rework.reports[-1].repaired_from = None
        case "unverified_reuse":
            rework.reuse[0].verified = False
        case "mock_reuse":
            rework.reuse[0].live = False
        case "no_pr":
            standard.receipts.clear()
        case "second_pr":
            rework.receipts = standard.receipts
        case "mock_pr":
            standard.receipts[0].simulated = True
        case "no_approval":
            standard.receipts[0].approved = False
    result = evaluate(*pair)
    assert result.status == "failed" and result.reasons


def test_missing_attestation_blocks_live_gate(pair):
    from worklore.pilot.preflight import evaluate

    pair[1].observation = None
    assert evaluate(*pair).status == "blocked"


def test_untrusted_file_cannot_override_gate(pair, tmp_path, monkeypatch):
    from worklore.pilot.evidence import read_evidence, write_evidence

    monkeypatch.setenv("WORKLORE_PILOT_SIGNING_KEY", "k"*32)
    monkeypatch.chdir(tmp_path)
    path = write_evidence(pair[0])
    assert read_evidence(path).scenario_id == pair[0].scenario_id
    data = json.loads(path.read_text(encoding="utf-8"))
    data["calls"][0]["simulated"] = True
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        read_evidence(path)


def test_missing_configuration_blocks_without_contacting_providers(monkeypatch):
    from worklore.pilot.preflight import preflight

    monkeypatch.setenv("WORKLORE_CONNECTOR_ORG", "")
    monkeypatch.setenv("WORKLORE_CONNECTOR_PROJECT", "")
    monkeypatch.setattr("subprocess.run", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("secret")))
    blockers = preflight()
    assert {"model", "repository", "runner"} <= {b.code for b in blockers}
    assert "secret" not in str(blockers)


def test_preflight_get_only_and_reports_independent_blockers(case, fresh_dsn, monkeypatch, tmp_path):
    import subprocess

    import httpx2

    from tests.workflow import Scenario
    from worklore.pilot.preflight import preflight
    from worklore.verification.runner import driver_digest

    s = Scenario(case)
    with s.tx() as tx:
        tx.execute("INSERT INTO project_repositories(project_id,repository,base_sha) VALUES (%s,'acme/pilot',%s)",
                   (s.project, "1"*40))
    model = f"WORKLORE_MODEL_{s.org.hex.upper()}_"
    repo = f"WORKLORE_GITHUB_{s.org.hex.upper()}_{s.project.hex.upper()}_"
    for name,value in {
        "WORKLORE_CONNECTOR_ORG":str(s.org), "WORKLORE_CONNECTOR_PROJECT":str(s.project),
        "WORKLORE_DATABASE_URL":fresh_dsn, "WORKLORE_PILOT_SIGNING_KEY":"k"*32,
        model+"BASE_URL":"https://model.invalid/v1", model+"API_KEY":"key", model+"DEFAULT":"shared",
        repo+"REPOSITORY":"acme/pilot", repo+"TOKEN":"token",
    }.items():
        monkeypatch.setenv(name,value)

    def request(client, method, url, **kwargs):
        assert method == "GET"
        if url == "https://model.invalid/v1/models":
            return httpx2.Response(200, json={"data":[{"id":"shared"}]})
        if url.endswith("/pulls"):
            return httpx2.Response(200,json=[])
        assert url == "https://api.github.com/repos/acme/pilot"
        return httpx2.Response(200,json={"full_name":"acme/pilot","permissions":{"push":True}})

    def inspect(cmd, **kwargs):
        if cmd[:3] == ["docker","image","inspect"]:
            return subprocess.CompletedProcess(cmd,0,stdout=("sha256:"+"f"*64+" "+driver_digest()).encode())
        assert "ls-remote" in cmd
        return subprocess.CompletedProcess(cmd,0,stdout=("1"*40+"\trefs/heads/main\n").encode())

    monkeypatch.setattr(httpx2.Client,"request", request)
    monkeypatch.setattr(subprocess,"run", inspect)
    monkeypatch.setenv("WORKLORE_OBJECTS", str(tmp_path / "missing-objects"))
    assert preflight() == []
    assert not (tmp_path / "missing-objects").exists()
    for key,expected in ((model+"API_KEY","model"),(repo+"TOKEN","repository")):
        with monkeypatch.context() as changed:
            changed.setenv(key,"")
            assert [b.code for b in preflight()] == [expected]
    with s.tx() as tx:
        tx.execute("UPDATE actors SET enabled=false WHERE owner_id=%s", (s.peer.id,))
    assert [b.code for b in preflight()] == ["roles"]
