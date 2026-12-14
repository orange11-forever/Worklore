"""Collect one confirmed baseline, not all calls made in its project or brief."""
import hashlib

from worklore.delivery.service import FAULTY_DIGEST
from worklore.pilot.evidence import (
    Call,
    Event,
    EvidenceBundle,
    Member,
    Receipt,
    Report,
    Reuse,
)
from worklore.pilot.preflight import DUTIES, check_calls
from worklore.verification import runner, wl128
from worklore.verification.artifacts import digest, file_digest
from worklore.verification.reports import command_digest, evidence_key
from worklore.verification.repository import read_tree

EVENTS = {"offered", "claimed", "done", "returned", "reassigned", "verified", "approved",
          "rejected", "paused", "blocked", "cancelled", "delivered", "reassign", "handoff_timeout"}
REVIEW_EVENTS = {
    "申请审核": "review_requested",
    "已批准，尚未向外部仓库交付": "approved",
    "已退回，请补充交付说明后重新申请": "review_returned",
    "已拒绝本次交付申请": "review_rejected",
    "已核对交付回执": "delivered",
}


def _records(tx, base):
    # Every completed model output must have a successful run AND its domain record.
    # Preparation tasks are reused across revisions, so scope those by the specific output.
    return tx.execute(
        """WITH personal AS (
              SELECT r.call_log_id,r.task_id,r.draft_id,r.assistant_id,s.id AS share_id,
                     (s.source_version=1 AND NOT EXISTS (
                         SELECT 1 FROM jsonb_each_text(s.fields) f
                         WHERE f.value IS DISTINCT FROM CASE f.key WHEN 'goal' THEN d.goal
                              WHEN 'checks' THEN d.checks WHEN 'technical_agreement' THEN d.technical_agreement END
                              OR NOT f.key=ANY(g.fields)
                     )) AS original,
                     ARRAY(SELECT 'draft:'||g.draft_id||':v'||r.source_version||':'||field
                           FROM unnest(g.fields) field ORDER BY field) AS refs
              FROM project_shares s JOIN personal_runs r ON r.draft_id=s.source_draft_id
                AND r.owner_id=s.owner_id AND r.org_id=s.org_id AND r.project_id=s.project_id
              JOIN private_grants g ON g.id=r.grant_id AND g.decision='allow'
              JOIN private_drafts d ON d.id=r.draft_id AND d.owner_id=s.owner_id AND d.org_id=s.org_id
              WHERE s.org_id=%(org_id)s AND s.project_id=%(project_id)s AND s.id=ANY(%(source_ids)s)
           ), graph AS (
              SELECT * FROM tasks WHERE baseline_id=%(id)s AND project_id=%(project_id)s AND org_id=%(org_id)s
           ), outputs AS (
              SELECT call_log_id AS log_id,draft_id AS run_output,CASE WHEN original THEN share_id END AS output_id,
                     assistant_id AS author,refs FROM personal
              UNION ALL SELECT call_id,id,id,NULL,source_ids::text[] FROM baseline_drafts
                WHERE id=%(draft_id)s AND brief_id=%(brief_id)s AND source_ids=%(source_ids)s
              UNION ALL SELECT DISTINCT plan_call_id,plan_call_id,plan_call_id,NULL::uuid,ARRAY[%(id)s::text] FROM graph
              UNION ALL SELECT call_id,id,id,author_id,ARRAY[task_id::text,baseline_id::text,base_sha]
                FROM artifacts WHERE baseline_id=%(id)s AND org_id=%(org_id)s AND project_id=%(project_id)s
              UNION ALL SELECT r.call_id,r.id,r.id,r.tester_id,
                    ARRAY[r.task_id::text,r.snapshot_id::text,s.suite_id::text,r.evidence_key]
                FROM verification_reports r JOIN snapshots s ON s.id=r.snapshot_id AND s.baseline_id=r.baseline_id
                WHERE r.baseline_id=%(id)s
              UNION ALL SELECT n.call_id,n.id,n.id,n.coordinator_id,
                    ARRAY[r.baseline_id::text,r.snapshot_id::text,r.id::text,r.evidence_key]
                FROM delivery_notes n JOIN verification_reports r ON r.id=n.report_id
                WHERE r.baseline_id=%(id)s AND n.org_id=%(org_id)s AND n.project_id=%(project_id)s
           )
           SELECT c.*,t.kind,o.run_output,
              CASE WHEN c.role=t.kind AND c.status='completed'
                     AND (o.author IS NULL OR o.author=c.actor_id)
                     AND c.input_refs[1:cardinality(o.refs)]=o.refs
                     AND EXISTS (SELECT 1 FROM task_runs a WHERE a.task_id=t.id AND a.executor_id=c.actor_id
                                 AND a.output_id=o.run_output AND a.outcome='done')
                   THEN o.output_id END AS output
           FROM model_calls c JOIN tasks t ON t.id=c.task_id AND t.org_id=c.org_id AND t.project_id=c.project_id
           LEFT JOIN outputs o ON o.log_id=c.id
           WHERE c.org_id=%(org_id)s AND c.project_id=%(project_id)s AND (
              t.id IN (SELECT id FROM graph) OR
              (t.kind='personal' AND t.id IN (SELECT task_id FROM personal) AND o.log_id IS NOT NULL) OR
              (t.brief_id=%(brief_id)s AND t.baseline_id IS NULL AND o.log_id IS NOT NULL))
           ORDER BY c.created_at,c.id""", base,
    ).fetchall()


def _redact(row):
    usage = row["usage"] or {}
    tokens = usage.get("total_tokens")
    if tokens is None and all(type(usage.get(k)) is int for k in ("prompt_tokens", "completion_tokens")):
        tokens = usage["prompt_tokens"] + usage["completion_tokens"]
    return Call(log_id=row["id"], task_id=row["task_id"], actor_id=row["actor_id"], role=row["role"],
                alias=row["model_alias"], model=digest(row["model"]) if row["model"] else None,
                call_id=digest(row["call_id"]) if row["call_id"] else None,
                elapsed_ms=row["elapsed_ms"], tokens=tokens, inputs=[digest(i) for i in row["input_refs"] if i],
                output_id=row["output"], simulated=row["simulated"], completed=row["status"] == "completed")


def _valid(tx, base, report, patch, suite):
    # Compare historical inputs, never reconstruct them from the *current* repository pointer.
    try:
        files = read_tree(base["project_id"], report["commit_sha"], candidate=True)
        snapshot = runner.Snapshot(report["base_sha"], report["commit_sha"], files)
        tests = runner.Suite(suite["source"], {k:v["test"] for k,v in suite["mapping"].items()},
                             suite["version"], suite["id"], {k:v["check"] for k,v in suite["mapping"].items()})
        grade = wl128.grade_wl128(runner.RawRun(
            [{"key":k, "steps":v["observations"]} for k,v in report["results"].items()],
            report["tests_passed"], "",
        ))
        return (all(a["digest"] == file_digest(a) and a["base_sha"] == snapshot.base_sha for a in (patch, suite))
                and files["filter.mjs"] == patch["source"] and files[runner.TEST_PATH] == suite["source"]
                and snapshot.digests == report["file_digests"]
                and grade.items == report["results"] and grade.passed == report["passed"]
                and report["route"] == ("review" if report["success"] else "rework")
                and report["check_version"] == wl128.VERSION and report["command_digest"] == command_digest()
                and report["image_id"].startswith("sha256:")
                and tx.execute("SELECT 1 FROM coverage_confirmations WHERE suite_id=%s AND created_at<=%s",
                               (suite["id"],report["created_at"])).fetchone() is not None
                and report["evidence_key"] == evidence_key(base, snapshot, tests, report["image_id"]))
    except (AttributeError, KeyError, ValueError, TypeError, RuntimeError, OSError):
        return False


def _reports(tx, base, records):
    files = {r["id"]:r for r in tx.execute(
        """SELECT * FROM artifacts WHERE baseline_id=%(id)s AND org_id=%(org_id)s AND project_id=%(project_id)s""",
        base,
    )}
    calls = {c["id"]: c for c in records}
    reports = []
    for r in tx.execute(
        """SELECT r.*,s.base_sha,s.commit_sha,s.patch_id,s.suite_id,s.file_digests,q.state AS route
           FROM verification_reports r JOIN tasks t ON t.id=r.task_id AND t.baseline_id=r.baseline_id
           JOIN snapshots s ON s.id=r.snapshot_id AND s.baseline_id=r.baseline_id
           LEFT JOIN report_routes q ON q.report_id=r.id
           WHERE r.baseline_id=%(id)s AND t.org_id=%(org_id)s AND t.project_id=%(project_id)s ORDER BY r.round""",
        base,
    ):
        patch, suite = files[r["patch_id"]], files[r["suite_id"]]
        refs = calls.get(patch["call_id"], {}).get("input_refs", [])
        known = (refs[3:] == ["rework"] and hashlib.sha256(patch["source"].encode()).hexdigest() == FAULTY_DIGEST
                 and not r["results"]["clear_owner"]["passed"])
        previous = reports[-1].id if reports else None
        linked = previous and refs[3:] == [str(previous)] and tx.execute(
            """SELECT 1 FROM task_runs a JOIN handoffs h ON h.id=a.handoff_id AND h.task_id=a.task_id
               WHERE a.task_id=%s AND a.output_id=%s AND h.baseline_id=%s AND %s=ANY(h.inputs)""",
            (patch["task_id"], patch["id"], base["id"], previous),
        ).fetchone()
        reports.append(Report(id=r["id"], patch_id=r["patch_id"], suite_id=r["suite_id"],
                              commit_sha=r["commit_sha"], passed=r["passed"], tests_passed=r["tests_passed"],
                              known_defect=known, repaired_from=previous if linked else None,
                              valid=_valid(tx, base, r, patch, suite)))
    return reports


def _reuse(tx, base):
    reuse = []
    for row in tx.execute(
        """SELECT b.id,k.source_failed_report_id,k.source_report_id,d->>'decision' AS decision,
                  d->'check_number' AS number,v.check_text,k.verification->>'probe' AS probe
           FROM baselines b CROSS JOIN LATERAL jsonb_array_elements(b.knowledge_decisions) d
           JOIN knowledge_revisions v ON v.id::text=d->>'revision_id' AND v.state='active'
           JOIN knowledge_proposals k ON k.id=v.proposal_id AND k.project_id=b.project_id AND k.org_id=b.org_id
           WHERE b.org_id=%(org_id)s AND b.project_id=%(project_id)s AND b.brief_id<>%(brief_id)s
             AND k.source_baseline_id=%(id)s AND d->>'source_baseline_id'=k.source_baseline_id::text
             AND d->>'check_text'=v.check_text AND d->>'proposal_id'=k.id::text
             AND d->>'source_failed_report_id'=k.source_failed_report_id::text
             AND d->>'source_report_id'=k.source_report_id::text AND d->'verification'=k.verification
             AND v.created_at<=b.created_at ORDER BY b.created_at""", base,
    ):
        target = tx.execute("SELECT * FROM baselines WHERE id=%s", (row["id"],)).fetchone()
        records = _records(tx, target)
        reports = _reports(tx, target, records)
        verified, live, calls = None, False, []
        if reports and row["decision"] == "adopt":
            last = reports[-1]
            suite = tx.execute("SELECT mapping FROM artifacts WHERE id=%s", (last.suite_id,)).fetchone()
            number = row["number"]
            verified = (last.valid and last.passed == 4 and last.tests_passed and row["probe"] == "clear_owner"
                        and type(number) is int and 1 <= number <= len(target["checks"])
                        and target["checks"][number-1] == row["check_text"]
                        and suite["mapping"]["clear_owner"]["check"] == number)
            calls = [_redact(r) for r in records]
            errors, _ = check_calls(calls, reports, _participants(tx, target, calls))
            live = not errors and target["confirmed_by"] != base["confirmed_by"]
        reuse.append(Reuse(baseline_id=row["id"], failed_id=row["source_failed_report_id"],
                           passed_id=row["source_report_id"], adopted=row["decision"] == "adopt",
                           verified=verified, live=live, call_ids=[c.call_id for c in calls if c.completed and c.call_id]))
    return reuse


def _deliveries(tx, base):
    receipts = []
    delivered_at = None
    for row in tx.execute(
        """SELECT d.*,q.scope,q.fingerprint,q.report_id,n.id AS notes_id,s.commit_sha AS verified_sha,
                  r.evidence_key,a.decision,b.repository AS bound
           FROM deliveries d JOIN tasks t ON t.id=d.task_id AND t.kind='deliver'
           JOIN review_decisions a ON a.id=d.decision_id AND a.review_id=d.review_id
           JOIN review_requests q ON q.id=d.review_id AND a.fingerprint=q.fingerprint
           JOIN delivery_notes n ON n.report_id=q.report_id AND n.version=q.notes_version
           JOIN verification_reports r ON r.id=q.report_id
           JOIN snapshots s ON s.id=r.snapshot_id
           LEFT JOIN repository_bindings b ON b.project_id=d.project_id AND b.org_id=d.org_id
           WHERE d.org_id=%(org_id)s AND d.project_id=%(project_id)s AND t.baseline_id=%(id)s""", base,
    ):
        scope = row["scope"]
        approved = (row["decision"] == "approve" and row["status"] == "delivered"
                    and row["pr_url"] == f"https://github.com/{row['repository']}/pull/{row['pr_number']}"
                    and (row["simulated"] or (row["bound"] == row["repository"] and row["repository"].count("/") == 1))
                    and row["commit_sha"] == row["verified_sha"] and row["fingerprint"] == digest(scope)
                    and scope.get("actions") == ["push", "create_pr"] and scope.get("baseline_id") == str(base["id"])
                    and all(scope.get(k) == str(row[k]) for k in (
                        "repository", "base_sha", "commit_sha", "work_branch", "target_branch",
                        "evidence_key", "org_id", "project_id", "task_id", "report_id")))
        receipts.append(Receipt(id=row["id"], report_id=row["report_id"], notes_id=row["notes_id"],
                                approved=approved, simulated=row["simulated"], pr_number=row["pr_number"]))
        if row["delivered_at"]:
            delivered_at = row["delivered_at"]
    return receipts, delivered_at


def _participants(tx, base, calls):
    actors = {(c.actor_id, DUTIES[c.role]) for c in calls}
    actors.update((r["actor_id"], DUTIES[r["kind"]]) for r in tx.execute(
        """SELECT a.actor_id,t.kind FROM task_assignees a JOIN tasks t ON t.id=a.task_id
           WHERE t.baseline_id=%s UNION SELECT a.executor_id,t.kind FROM task_runs a
           JOIN tasks t ON t.id=a.task_id WHERE t.baseline_id=%s""", (base["id"], base["id"]),
    ))
    return [Member(actor_id=a, role=r) for a,r in sorted(actors)]


def capture(tx, base, observation):
    records = _records(tx, base)
    calls = [_redact(r) for r in records]
    tasks = tx.execute("SELECT * FROM tasks WHERE baseline_id=%s", (base["id"],)).fetchall()
    events = [Event(**(e | {"event": REVIEW_EVENTS.get(e["event"], e["event"])})) for e in tx.execute(
        """SELECT task_id,event,version FROM task_events WHERE task_id=ANY(%s) AND event=ANY(%s)
           ORDER BY created_at,id""", ([t["id"] for t in tasks], [*EVENTS, *REVIEW_EVENTS]),
    )]
    # Graph tasks own their budgets (including connector writes). Preparation
    # tasks span revisions, so charge only the epoch producing each selected output.
    prep = tx.execute(
        """SELECT count(*) AS n FROM call_reservations c JOIN task_runs a USING (task_id,epoch)
           JOIN tasks t ON t.id=a.task_id AND t.org_id=a.org_id
           WHERE t.project_id=%s AND t.org_id=%s AND t.baseline_id IS NULL
             AND a.output_id=ANY(%s) AND a.outcome='done' AND c.action<>'model'""",
        (base["project_id"], base["org_id"], [r["run_output"] for r in records if r["run_output"]]),
    ).fetchone()
    tools = prep["n"] + sum(t["tools_used"] for t in tasks)
    approval = tx.execute(
        """SELECT count(*) AS n,sum(extract(epoch FROM (d.created_at-q.created_at))*1000)::bigint AS ms
           FROM review_requests q JOIN verification_reports r ON r.id=q.report_id
           LEFT JOIN review_decisions d ON d.review_id=q.id WHERE r.baseline_id=%s""", (base["id"],),
    ).fetchone()
    reports = _reports(tx, base, records)
    receipts, delivered = _deliveries(tx, base)
    reuse = _reuse(tx, base)
    elapsed = round((delivered-base["created_at"]).total_seconds()*1000) if delivered else None
    metrics = {"manual_relays": observation.manual_relays if observation else None,
                   "control_ms": observation.control_ms if observation else None, "delivery_ms": elapsed,
                   "pr_count": sum(bool(r.pr_number) for r in receipts), "approval_attempts": approval["n"],
                   "approval_wait_ms": approval["ms"], "tool_calls": tools, "model_calls": len(calls),
                   "tokens": sum(c.tokens for c in calls) if all(c.tokens is not None for c in calls) else None,
                   "rework_rounds": sum(t["repair_count"] for t in tasks), "adoptions": sum(r.adopted for r in reuse)}
    return EvidenceBundle(org_id=base["org_id"], project_id=base["project_id"], scenario_id=base["id"],
                          brief_id=base["brief_id"], observation=observation,
                          participants=_participants(tx, base, calls), calls=calls,
                          reports=reports, receipts=receipts, reuse=reuse, events=events, metrics=metrics)
