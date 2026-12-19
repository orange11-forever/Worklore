"""Smoke test for the installed wheel, run with python -I outside the source tree."""

from pathlib import Path

from fastapi.testclient import TestClient

from worklore.db import PACKAGE
from worklore.ui.dev import build_dev_app


def main() -> None:
    if PACKAGE.is_relative_to(Path(__file__).resolve().parents[1] / "src"):
        raise RuntimeError("Install the built wheel instead of using an editable checkout")

    required = (
        "migrations/001_identity.sql",
        "migrations/001_z_admin_scope.sql",
        "migrations/002_sharing.sql",
        "migrations/002_z_membership_identity.sql",
        "migrations/003_accounts.sql",
        "migrations/004_credentials.sql",
        "migrations/005_workspace_context.sql",
        "migrations/006_invitations.sql",
        "migrations/007_membership_lifecycle.sql",
        "migrations/008_project_roles.sql",
        "migrations/009_agent_registry.sql",
        "migrations/010_calls.sql",
        "migrations/011_baseline.sql",
        "migrations/012_tasks.sql",
        "migrations/013_handoffs.sql",
        "migrations/014_runs.sql",
        "migrations/014_z_stop_codes.sql",
        "migrations/015_artifacts.sql",
        "migrations/016_reports.sql",
        "migrations/017_approvals.sql",
        "migrations/018_delivery.sql",
        "migrations/019_knowledge.sql",
        "migrations/020_pilot.sql",
        "migrations/021_delivery_lineage.sql",
        "migrations/022_goal_sources.sql",
        "goals/contracts.py",
        "goals/scope.py",
        "migrations/023_source_bindings.sql",
        "sources/catalog.py",
        "sources/sync.py",
        "sources/local.py",
        "sources/github.py",
        "templates/sources.html",
        "migrations/024_goal_requests.sql",
        "migrations/025_goal_plans.sql",
        "migrations/026_goal_execution.sql",
        "migrations/027_goal_questions.sql",
        "migrations/028_goal_revisions.sql",
        "migrations/029_development.sql",
        "migrations/030_remote_development.sql",
        "development/remote.py",
        "development/feedback.py",
        "templates/development_feedback.html",
        "development/pipeline.py",
        "development/checks.py",
        "templates/development.html",
        "goals/plan.py",
        "goals/planner.py",
        "goals/dispatch.py",
        "goals/execution.py",
        "goals/operations.py",
        "goals/progress.py",
        "goals/questions.py",
        "goals/decisions.py",
        "goals/replan.py",
        "goals/history.py",
        "goals/workspace.py",
        "templates/goal_plan.html",
        "templates/goal_question.html",
        "templates/goal_history.html",
        "goals/service.py",
        "goals/analysis.py",
        "goals/routes.py",
        "templates/goal.html",
        "templates/goals.html",
        "delivery/github.py",
        "delivery/reconcile.py",
        "knowledge/checklists.py",
        "pilot/evidence.py",
        "pilot/preflight.py",
        "templates/delivery.html",
        "templates/knowledge.html",
        "templates/coverage.html",
        "templates/task_evidence.html",
        "templates/review.html",
        "templates/review_links.html",
        "runner/Dockerfile",
        "runner/run.mjs",
        "examples/task-board/filter.mjs",
        "examples/task-board/tasks.json",
        "examples/task-board/index.html",
        "templates/briefs.html",
        "templates/task.html",
        "worker.py",
        "templates/members.html",
        "templates/project_new.html",
        "templates/project_members.html",
        "templates/agents.html",
        "templates/project_agents.html",
        "templates/private.html",
        "templates/inbox.html",
        "templates/login.html",
        "templates/register.html",
        "templates/profile.html",
        "templates/organizations.html",
        "templates/invite.html",
        "templates/join.html",
        "templates/request_error.html",
    )
    for relative in required:
        if not (PACKAGE / relative).is_file():
            raise FileNotFoundError(relative)
    from worklore.verification.runner import sample_files
    if set(sample_files()) != {"index.html", "filter.mjs", "tasks.json"}:
        raise RuntimeError("Unexpected task board assets")
    if (PACKAGE / "tests").exists() or any(PACKAGE.rglob("faulty.mjs")) or any(PACKAGE.rglob("fixed.mjs")):
        raise RuntimeError("Test answers must stay outside the wheel")

    with TestClient(build_dev_app()) as client:
        for url in (
            "/dev/ui",
            "/static/ui/worklore.css",
            "/static/ui/worklore.js",
            "/static/ui/icons.svg",
            "/brand/worklore-logo.svg",
            "/brand/worklore-mark.svg",
        ):
            response = client.get(url)
            response.raise_for_status()
            if not response.content:
                raise RuntimeError(f"Empty resource: {url}")
    print("Wheel smoke test passed")


if __name__ == "__main__":
    main()
