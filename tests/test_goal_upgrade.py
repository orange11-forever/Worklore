"""Restore the existing WL-128 flow into a 021 schema and upgrade it in place."""
from uuid import uuid4

from psycopg import sql
from psycopg.conninfo import make_conninfo

from worklore import db
from worklore.delivery.service import deliver


def test_upgrade_021_preserves_history(test_dsn, approved, monkeypatch):
    scenario, scope, repo = approved
    assert deliver(scope.decision_id, transaction=scenario.tx, repository=repo).status == "delivered"
    name = "upgrade_" + uuid4().hex
    dsn = make_conninfo(test_dsn, options="-csearch_path=" + name)
    with db.transaction(test_dsn) as tx:
        tx.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
        source = tx.execute("SELECT current_schema() s").fetchone()["s"]
    try:
        old = [p for p in db._migration_paths() if p.name[:3] <= "021"]
        with monkeypatch.context() as patch:
            patch.setattr(db, "_migration_paths", lambda: old)
            db.migrate(dsn)
        # Only the columns that existed at 021. Triggers reconstruct task_assignees.
        with db.transaction(dsn) as tx:
            for table in ("organizations", "accounts", "actors", "org_memberships", "sessions", "projects",
                          "project_members", "project_role_assignments", "agent_configs", "briefs", "model_calls",
                          "baseline_drafts", "baselines", "workflow_assignments", "tasks", "handoffs", "artifacts",
                          "snapshots", "verification_reports", "delivery_notes", "review_requests",
                          "review_decisions", "deliveries"):
                fields = tx.execute("""SELECT column_name FROM information_schema.columns
                    WHERE table_schema=current_schema() AND table_name=%s AND is_generated='NEVER'
                    ORDER BY ordinal_position""", (table,)).fetchall()
                cols = sql.SQL(",").join(sql.Identifier(r["column_name"]) for r in fields)
                tx.execute(sql.SQL("INSERT INTO {} ({}) SELECT {} FROM {}").format(
                    sql.Identifier(table), cols, cols, sql.Identifier(source, table)))

        def snapshot():
            with db.transaction(dsn) as tx:
                return {name: tx.execute(sql.SQL("SELECT * FROM {} ORDER BY 1").format(sql.Identifier(name))).fetchall()
                        for name in ("baselines", "tasks", "handoffs", "review_decisions", "deliveries", "sessions")}

        before = snapshot()
        assert before["deliveries"][0]["status"] == "delivered"
        assert "022_goal_sources.sql" in db.migrate(dsn)
        assert db.migrate(dsn) == []
        assert snapshot() == before
        with db.transaction(dsn) as tx:
            assert tx.execute("SELECT workflow FROM briefs").fetchone()["workflow"] == "wl128"
            assert not tx.execute("SELECT 1 FROM goal_scopes").fetchone()
    finally:
        with db.transaction(test_dsn) as tx:
            tx.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))
