"""Negative cases for the two repository entry points and stale approvals."""
import json
from uuid import uuid4

import httpx2
import pytest
from fastapi import HTTPException

from tests.fakes.repository import LocalRepository
from tests.goal_case import configure, create, fields
from tests.source_case import SourceCase
from worklore.delivery.service import import_base
from worklore.goals.contracts import WriteRequest
from worklore.sources import catalog, github
from worklore.sources.sync import fragments


@pytest.mark.parametrize("raw", [b"AWS_SECRET_ACCESS_KEY=DEMO_CANARY_VALUE",
                                 b"Authorization: Basic DEMO_CANARY_VALUE", b"\x01\x02\x03"])
def test_sensitive_or_non_text_never_reaches_a_model(raw):
    from worklore.sources.content import safe_text
    assert safe_text(raw) is None


def test_envrc_filtered():
    from types import SimpleNamespace

    from worklore.sources.content import collect_tree
    snapshot = collect_tree(SimpleNamespace(paths=["src"]), "a"*40,
                            [("src/.envrc", "100644", 4, "b"*40)], lambda oid: b"demo")
    assert not snapshot.entries and snapshot.omitted


def test_secret_in_direct_input_and_share_is_rejected(case):
    from tests.workflow import Scenario
    s = configure(Scenario(case))
    data = "Authorization: Basic DEMO_CANARY_VALUE"
    assert s.post(s.start, **fields(s, text=data)).status_code == 422
    assert s.post(s.start, **fields(s, refs=[s.share(data)])).status_code == 422
    assert not s.calls


def test_legacy_import_obeys_project_source(case, tmp_path, monkeypatch):
    s = SourceCase(case, tmp_path, monkeypatch, github=True)
    s.register()
    monkeypatch.setenv("WORKLORE_OBJECTS", str(tmp_path / "objects"))
    repo = LocalRepository.sample(s.org, s.project, tmp_path)
    with pytest.raises(ValueError, match="仓库"):
        import_base(repo, transaction=s.tx)
    assert not s.one("SELECT 1 FROM repository_bindings")


def test_source_receipt_lost_grant(case, tmp_path, monkeypatch):
    s = SourceCase(case, tmp_path, monkeypatch)
    key = s.register()
    request = WriteRequest(s.owner, uuid4(), 2)
    with s.tx() as tx:
        catalog.approve(tx, WriteRequest(s.owner, uuid4(), 1), key)
        catalog.enable(tx, request, key, (s.owner.id,))
        tx.execute("DELETE FROM project_members WHERE project_id=%s AND actor_id=%s", (s.project, s.owner.id))
        from worklore.projects.access import insert_assignments
        insert_assignments(tx, s.org, s.project, s.owner.id, {"owner"})
    with s.tx() as tx, pytest.raises(HTTPException):
        catalog.enable(tx, request, key, (s.owner.id,))


def test_revoked_catalog_does_not_disclose_old_snapshot(case, tmp_path, monkeypatch):
    s = SourceCase(case, tmp_path, monkeypatch)
    s.enable()
    s.refresh()
    ref = s.files()["guide.md"]
    s.cfg.write_text(json.dumps({"report": s.config | {"paths": ["src"]}}), encoding="utf8")
    with pytest.raises(ValueError):
        s.refresh()
    with s.tx() as tx, pytest.raises(HTTPException):
        fragments(tx, s.owner, ref, 1, 1)


def test_failed_remote_does_not_expire_local(case, tmp_path, monkeypatch):
    s = configure(SourceCase(case, tmp_path, monkeypatch))
    s.git("remote", "add", "origin", "https://github.com/team/report.git")
    s.cfg.write_text(json.dumps({"report": s.config | {"github": "team/report"}}), encoding="utf8")
    s.enable()
    s.refresh()
    ref = s.files()["guide.md"]
    monkeypatch.setattr(github, "transport", httpx2.MockTransport(lambda req: httpx2.Response(403)))
    with pytest.raises(ValueError):
        s.refresh("github")
    assert s.post(s.start, **fields(s, refs=[ref.id])).status_code == 303


def test_old_form_cannot_submit_against_new_snapshot(case, tmp_path, monkeypatch):
    s = configure(SourceCase(case, tmp_path, monkeypatch))
    s.enable()
    s.refresh()
    stale = fields(s)
    s.git("commit", "--allow-empty", "-m", "changed baseline")
    s.refresh()
    assert s.post(s.start, **stale).status_code == 409
    assert not s.calls


def test_revoked_draft_cannot_be_replaced_by_identifier(case, tmp_path, monkeypatch):
    s = configure(SourceCase(case, tmp_path, monkeypatch))
    version = s.enable()
    s.refresh()
    path = create(s, refs=[s.files()["guide.md"].id])
    with s.tx() as tx:
        catalog.disable(tx, WriteRequest(s.owner, uuid4(), version), s.binding)
    assert s.get(path).status_code == 404
    assert s.post(path + "/revise", version=2, **fields(s)).status_code in (404,409)
    assert len(s.calls) == 2
