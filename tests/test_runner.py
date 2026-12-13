from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from worklore.verification.runner import (
    CHECK_COMMAND,
    RunnerBlocked,
    Snapshot,
    Suite,
    run_checks,
    sample_files,
)
from worklore.verification.wl128 import grade_wl128

FIXTURES = Path(__file__).parent / "fixtures" / "wl128"


def permit(seconds=90):
    return SimpleNamespace(deadline=datetime.now(UTC) + timedelta(seconds=seconds), action="run_checks")


def sample(version):
    files = sample_files()
    assert set(files) == {"index.html", "tasks.json", "filter.mjs"}
    files["filter.mjs"] = (FIXTURES / f"{version}.mjs").read_text(encoding="utf8")
    files["tests/owner.test.mjs"] = (FIXTURES / "owner.test.mjs").read_text(encoding="utf8")
    suite = Suite(files["tests/owner.test.mjs"], {k: k for k in ("owner", "unassigned", "combined", "clear_owner")})
    return Snapshot("1" * 40, "2" * 40, files), suite


def test_reference_runs(runner_image):
    for version, passed in (("faulty", 3), ("fixed", 4)):
        raw = run_checks(*sample(version), permit())
        result = grade_wl128(raw)
        assert result.passed == passed, raw
        assert raw.tests_passed == (version == "fixed")
        if version == "fixed":
            assert set(result.items["clear_owner"]["actual"]["ids"]) == {"T1", "T3", "T4"}
            for tampered in (raw.results[:-1], raw.results + raw.results[:1], [{"passed": True}]):
                assert grade_wl128(replace(raw, results=tampered)).passed < 4


def test_no_host_fallback(monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(RunnerBlocked):
        run_checks(*sample("fixed"), permit())


def test_invalid_observations_stay_out_of_evidence():
    from worklore.verification.wl128 import PROBES

    bad = {"state": {"owner": "", "status": ""}, "ids": ["T1\x00"]}
    rows = [{"key": k, "steps": [bad] * len(v)} for k, v in PROBES.items()]
    grade = grade_wl128(SimpleNamespace(results=rows))
    assert grade.passed == 0
    assert all(row["actual"] is None and row["failure"]["actual"] is None for row in grade.items.values())


def test_duplicate_mapping_or_incorrect_clear_protocol(runner_image):
    snap, suite = sample("fixed")
    snap = replace(snap, files={**snap.files, "tests/owner.test.mjs": suite.source + '\ntest("owner", () => {});'})
    duplicate = replace(suite, source=snap.files["tests/owner.test.mjs"])
    assert not run_checks(snap, duplicate, permit()).tests_passed
    snap, suite = sample("fixed")
    broken = snap.files["filter.mjs"].replace('next.owner = "";', 'next.owner = action.value;')
    snap = replace(snap, files={**snap.files, "filter.mjs": broken})
    assert grade_wl128(run_checks(snap, suite, permit())).passed == 3


def test_illegal_input():
    snap, suite = sample("fixed")
    with pytest.raises(RunnerBlocked):
        run_checks(snap, suite, permit(0))
    with pytest.raises(ValueError):
        run_checks(replace(snap, files=snap.files | {"../filter.mjs": ""}), suite, permit())
    with pytest.raises(ValueError):
        run_checks(snap, suite, permit(), command=CHECK_COMMAND + ("extra",))


def test_infinite_candidate_does_not_pass(runner_image):
    snap, suite = sample("fixed")
    with pytest.raises(TypeError):
        snap.files["filter.mjs"] = "while (true) {}"
    snap = replace(snap, files={**snap.files, "filter.mjs": "while (true) {}"})
    with pytest.raises(RunnerBlocked):
        run_checks(snap, suite, permit(2))


def test_observe_actual_fields_even_with_custom_serialization(runner_image):
    snap, suite = sample("fixed")
    source = snap.files["filter.mjs"].replace(
        "return {state: next, ids: visible.map(t => t.id)};",
        "return {state:next, ids:[], toJSON(){ return {state:next, ids:visible.map(t=>t.id)}; }};",
    )
    snap = replace(snap, files={**snap.files, "filter.mjs": source})
    assert grade_wl128(run_checks(snap, suite, permit())).passed == 0
