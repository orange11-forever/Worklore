import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from tests.source_case import SourceCase
from worklore.goals.contracts import WriteRequest


def test_binding_needs_both_scopes(case, tmp_path, monkeypatch):
    from worklore.sources import catalog
    s = SourceCase(case, tmp_path, monkeypatch)
    key = s.register()
    with pytest.raises((ValueError, HTTPException)):
        s.refresh()
    with s.tx() as tx, pytest.raises(HTTPException):
        catalog.approve(tx, WriteRequest(s.peer, uuid4(), 1), key)
    with s.tx() as tx, pytest.raises(HTTPException):
        catalog.enable(tx, WriteRequest(s.owner, uuid4(), 1), key, (s.owner.id,))
    with s.tx() as tx:
        request = WriteRequest(s.owner, uuid4(), 1)
        assert catalog.approve(tx, request, key) == catalog.approve(tx, request, key) == 2
    with pytest.raises((ValueError, HTTPException)):
        s.refresh()


def test_catalog_rejects_mismatched_project_and_paths(case, tmp_path, monkeypatch):
    s = SourceCase(case, tmp_path, monkeypatch)
    for change in ({"project_id": str(uuid4())}, {"paths": ["../secrets"]}, {"ref": "--all"}):
        s.cfg.write_text(json.dumps({"report": s.config | change}), encoding="utf8")
        with pytest.raises(ValueError):
            s.register()


def test_revoke_reader_before_replay(case, tmp_path, monkeypatch):
    from worklore.goals.scope import resolve_refs
    from worklore.sources import catalog
    s = SourceCase(case, tmp_path, monkeypatch)
    version = s.enable()
    s.refresh()
    ref = s.files()["src/index.py"]
    with s.tx() as tx:
        assert resolve_refs(tx, s.agent, s.project, (ref.id,)) == (ref,)
        catalog.disable(tx, WriteRequest(s.owner, uuid4(), version), s.binding)
    for actor in (s.owner, s.agent, s.peer):
        with s.tx() as tx, pytest.raises(HTTPException):
            resolve_refs(tx, actor, s.project, (ref.id,))


def test_cli_register_then_sync(case, tmp_path, monkeypatch, fresh_dsn, capsys):
    import sys

    from worklore import cli

    s = SourceCase(case, tmp_path, monkeypatch)
    monkeypatch.setenv("WORKLORE_DATABASE_URL", fresh_dsn)
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **kw: pytest.fail("unexpected web server"))
    monkeypatch.setattr(sys, "argv", ["worklore", "source-register", "--org", str(s.org),
                                     "--project", str(s.project), "--alias", "report"])
    cli.main()
    registered = s.one("SELECT id,state FROM source_bindings")
    assert registered["state"] == "pending" and str(registered["id"]) in capsys.readouterr().out
    s.enable()
    monkeypatch.setattr(sys, "argv", ["worklore", "source-sync", "--binding", str(s.binding), "--origin", "local"])
    cli.main()
    assert "快照编号" in capsys.readouterr().out
    assert s.files()["guide.md"].revision == s.sha
