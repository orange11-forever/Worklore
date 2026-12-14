"""An explicit live check reads signed files only and never calls a connector."""
import os
from pathlib import Path

import pytest

from worklore.pilot.evidence import read_evidence
from worklore.pilot.preflight import evaluate


@pytest.mark.live
def test_pilot_evidence(request):
    paths = [os.getenv("WORKLORE_STANDARD_EVIDENCE"), os.getenv("WORKLORE_REWORK_EVIDENCE")]
    if not any(paths) and not request.config.getoption("markexpr"):
        pytest.skip("未指定真实试点证据。请使用 -m live 进行验收")
    if not all(paths):
        pytest.fail("blocked · 缺少正常交付或隔离返工证据", pytrace=False)
    try:
        verdict = evaluate(*(read_evidence(Path(path)) for path in paths))
    except ValueError as exc:
        pytest.fail(f"blocked · {exc}", pytrace=False)
    if verdict.status != "passed":
        pytest.fail(verdict.status + "\n" + "\n".join(verdict.reasons), pytrace=False)
