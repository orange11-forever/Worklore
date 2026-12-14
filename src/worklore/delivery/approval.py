"""Approval is a decision about one exact candidate, never a delivery receipt."""
import json
from dataclasses import asdict, dataclass
from uuid import UUID, uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from worklore.db import Tx
from worklore.identity.accounts import Actor
from worklore.identity.commands import Command, expect_version
from worklore.identity.policy import project_scope
from worklore.identity.session import lock_organization
from worklore.projects.access import require_capability
from worklore.tasks import events, handoff
from worklore.verification.artifacts import digest, role_key
from worklore.verification.reports import current_evidence, report_reusable

CHECKLIST = {"target": "目标仓库与分支", "diff": "改动范围", "report": "验证报告", "notes": "交付说明"}
CHECKLIST_VERSION = 1
ACTIONS = ("push", "create_pr")


@dataclass(frozen=True)
class Candidate:
    org_id: UUID
    project_id: UUID
    task_id: UUID
    baseline_id: UUID
    baseline_version: int
    snapshot_id: UUID
    suite_id: UUID
    report_id: UUID
    evidence_key: str
    report_digest: str
    base_sha: str
    commit_sha: str
    repository: str
    repository_version: int
    work_branch: str
    target_branch: str
    coordinator_id: UUID
    coordinator_key: str
    requester_id: UUID
    requester_key: str
    reviewer_id: UUID
    reviewer_key: str
    review_version: int
    notes_version: int
    notes_digest: str
    actions: tuple[str, ...]
    checklist_version: int

    def scope(self):
        return json.loads(json.dumps(asdict(self), default=str))


@dataclass(frozen=True)
class Review:
    id: UUID
    reviewer_id: UUID
    report_id: UUID
    notes_version: int
    review_version: int
    fingerprint: str


@dataclass(frozen=True)
class Decision:
    id: UUID
    review_id: UUID
    reviewer_id: UUID
    decision: str
    reason: str


@dataclass(frozen=True)
class ApprovalScope(Candidate):
    review_id: UUID
    decision_id: UUID


def changed():
    return HTTPException(409, "本次审核范围或授权已变更，请重新核对并申请审核")


def source(tx, report_id, org_id):
    """Read the active graph, including the assigned delivery coordinator (not the first available one)."""
    row = tx.execute(
        """SELECT t.*,v.id AS verify_id,r.id AS report_id,r.evidence_key,r.snapshot_id,
                  r.results,r.steps,r.explanation,r.raw_log,r.round,s.suite_id,s.base_sha,s.commit_sha,
                  b.version AS baseline_version,b.goal,b.checks,w.reviewer AS reviewer_id,w.review_version,
                  p.repository,p.version AS repository_version,p.work_branch,p.target_branch,
                  a.version AS agent_version,g.grant_id,c.model_alias
           FROM verification_reports r JOIN tasks v ON v.id=r.task_id AND v.baseline_id=r.baseline_id
           JOIN tasks t ON t.baseline_id=v.baseline_id AND t.kind='deliver'
           JOIN snapshots s ON s.id=r.snapshot_id AND s.baseline_id=t.baseline_id
           JOIN baselines b ON b.id=t.baseline_id JOIN briefs f ON f.id=b.brief_id AND f.baseline_version=b.version
           JOIN workflow_assignments w ON w.baseline_id=b.id AND w.org_id=t.org_id
           JOIN project_repositories p ON p.project_id=t.project_id AND p.base_sha=s.base_sha
           JOIN actors a ON a.id=t.executor_id AND a.org_id=t.org_id AND a.enabled
           JOIN agent_configs c ON c.actor_id=a.id AND c.org_id=a.org_id
           JOIN project_role_assignments g ON g.actor_id=a.id AND g.project_id=t.project_id AND g.role='coordinator'
           WHERE r.id=%s AND t.org_id=%s AND v.kind='verify' AND v.state='done' AND v.output_id=r.id AND r.success""",
        (report_id, org_id),
    ).fetchone()
    if not row or row["state"] not in ("waiting", "approved") or row["repository"].startswith("rework/"):
        raise changed()
    return row


def authorize(tx, row, requester_id):
    org, project = row["org_id"], row["project_id"]
    project_scope(tx, org, requester_id, project, "manage_members")
    project_scope(tx, org, row["reviewer_id"], project, "review")
    handoff.require_access(tx, row)
    if not report_reusable(tx, row["report_id"]):
        raise changed()


def latest_notes(tx, report_id):
    return tx.execute(
        """SELECT n.*,q.id AS review_id,q.fingerprint,q.delivery_version,q.scope,q.reviewer_id,q.review_version,
                  d.id AS decision_id,d.decision,d.reason,d.checklist_version
           FROM delivery_notes n LEFT JOIN review_requests q ON q.report_id=n.report_id AND q.notes_version=n.version
           LEFT JOIN review_decisions d ON d.review_id=q.id
           WHERE n.report_id=%s ORDER BY n.version DESC LIMIT 1""", (report_id,),
    ).fetchone()


def bind(tx, row, note) -> Candidate:
    org, project = row["org_id"], row["project_id"]
    owner = role_key(tx, org, project, note["requester_id"], "owner")
    reviewer = role_key(tx, org, project, row["reviewer_id"], "reviewer")
    if not owner or not reviewer or note["coordinator_id"] != row["executor_id"]:
        raise changed()
    return Candidate(
        org_id=org, project_id=project, task_id=row["id"], baseline_id=row["baseline_id"],
        baseline_version=row["baseline_version"], snapshot_id=row["snapshot_id"], suite_id=row["suite_id"],
        report_id=row["report_id"], evidence_key=row["evidence_key"],
        report_digest=digest([row["results"], row["steps"], row["explanation"], row["raw_log"], row["round"]]),
        base_sha=row["base_sha"], commit_sha=row["commit_sha"], repository=row["repository"],
        repository_version=row["repository_version"], work_branch=row["work_branch"], target_branch=row["target_branch"],
        coordinator_id=row["executor_id"], coordinator_key=digest([row["grant_id"], row["agent_version"]]),
        requester_id=note["requester_id"], requester_key=owner, reviewer_id=row["reviewer_id"], reviewer_key=reviewer,
        review_version=row["review_version"], notes_version=note["version"],
        notes_digest=digest([note["id"], note["call_id"], note["summary"]]),
        actions=ACTIONS, checklist_version=CHECKLIST_VERSION,
    )


def _live(tx, report_id):
    ref = tx.execute("SELECT org_id FROM delivery_notes WHERE report_id=%s LIMIT 1", (report_id,)).fetchone()
    if not ref:
        raise changed()
    lock_organization(tx, ref["org_id"])
    row = source(tx, report_id, ref["org_id"])
    note = latest_notes(tx, report_id)
    authorize(tx, row, note["requester_id"])
    return row, note, bind(tx, row, note)


def current_candidate(tx: Tx, report_id: UUID) -> Candidate:
    return _live(tx, report_id)[2]


def request_review(tx: Tx, report_id: UUID, notes_version: int, *, review_id: UUID | None = None) -> Review:
    row, note, current = _live(tx, report_id)
    expect_version(note["version"], notes_version)
    if note["review_id"]:
        raise changed()
    scope = current.scope()
    fingerprint = digest(scope)
    record = tx.execute(
        """INSERT INTO review_requests
             (id,org_id,project_id,report_id,notes_version,reviewer_id,review_version,delivery_version,
              scope,people,fingerprint)
           SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,
                  jsonb_build_object('requester',o.display_name,'coordinator',a.display_name,'reviewer',r.display_name),%s
           FROM actors o,actors a,actors r WHERE o.id=%s AND a.id=%s AND r.id=%s
           RETURNING id,reviewer_id,report_id,notes_version,review_version,fingerprint""",
        (review_id or uuid4(), current.org_id, current.project_id, report_id, notes_version, current.reviewer_id,
         current.review_version, row["version"] + 1, Jsonb(scope), fingerprint,
         current.requester_id, current.coordinator_id, current.reviewer_id),
    ).fetchone()
    tx.execute("""UPDATE tasks SET state='waiting',reason='等待指定审核人决定',output_id=NULL,version=version+1
                  WHERE id=%s""", (current.task_id,))
    events.record(tx, current.task_id, "申请审核", current.requester_id, recipient_id=current.reviewer_id)
    return Review(**record)


def review_row(tx, review_id, org_id):
    row = tx.execute("SELECT * FROM review_requests WHERE id=%s AND org_id=%s", (review_id, org_id)).fetchone()
    if not row:
        raise HTTPException(404, "审核申请不可用")
    return row


def matches(row, note, candidate, *, approved=False):
    scope = candidate.scope()
    if (not note["review_id"] or note["scope"] != scope or note["fingerprint"] != digest(scope)
            or note["reviewer_id"] != candidate.reviewer_id or note["review_version"] != candidate.review_version
            or row["version"] != note["delivery_version"] + int(approved)):
        return False
    if approved:
        return (note["checklist_version"] == CHECKLIST_VERSION
                and row["state"] == "approved" and row["output_id"] == note["decision_id"]
                and note["decision"] == "approve")
    return row["state"] == "waiting" and not note["decision_id"]


def pending(tx, row, note):
    """Cheap list view. Opening and deciding a review also revalidate the Git evidence."""
    try:
        return bool(note and current_evidence(tx, row["report_id"]) and matches(row, note, bind(tx, row, note)))
    except HTTPException:
        return False


def decide(tx: Tx, reviewer: Actor, review_id: UUID, decision: str, *, reason="", checks=(),
           command_id=None, expected_version=None, fingerprint=None) -> Decision:
    lock_organization(tx, reviewer.org_id)
    review = review_row(tx, review_id, reviewer.org_id)
    require_capability(tx, reviewer, review["project_id"], "review")
    if reviewer.id != review["reviewer_id"]:
        raise HTTPException(403, "仅指定的真人审核人可以决定")
    reason = reason.strip()
    if decision not in ("approve", "return", "reject"):
        raise HTTPException(422, "决定无效")
    if len(reason) > 2000 or "\x00" in reason or (decision != "approve" and not reason):
        raise HTTPException(422, "请填写有效的退回或拒绝原因")
    if decision == "approve" and sorted(checks) != sorted(CHECKLIST):
        raise HTTPException(422, "批准前请完成全部核对项")
    if expected_version is not None:
        expect_version(review["review_version"], expected_version)
    if fingerprint is not None and fingerprint != review["fingerprint"]:
        raise changed()
    cmd = Command.prepare(reviewer, command_id or uuid4(), "review.decide",
                          [review_id, decision, reason, sorted(checks), expected_version, fingerprint])
    if prior := cmd.replay(tx):
        if decision == "approve":
            row, note, current = _live(tx, review["report_id"])
            if note["decision_id"] != prior or not matches(row, note, current, approved=True):
                raise changed()
        elif (role_key(tx, reviewer.org_id, review["project_id"], reviewer.id, "reviewer")
              != review["scope"]["reviewer_key"] or not tx.execute(
                  """SELECT 1 FROM workflow_assignments w JOIN verification_reports r USING (baseline_id)
                     WHERE r.id=%s AND w.reviewer=%s AND w.review_version=%s""",
                  (review["report_id"], reviewer.id, review["review_version"]),
              ).fetchone()):
            raise changed()
        return Decision(**tx.execute(
            "SELECT id,review_id,reviewer_id,decision,reason FROM review_decisions WHERE id=%s", (prior,)
        ).fetchone())
    row, note, current = _live(tx, review["report_id"])
    if (note["review_id"] != review_id or current.reviewer_id != reviewer.id
            or current.scope() != review["scope"] or not matches(row, note, current)):
        raise changed()
    saved = tx.execute(
        """INSERT INTO review_decisions (review_id,reviewer_id,fingerprint,decision,reason,checklist_version)
           VALUES (%s,%s,%s,%s,%s,%s) RETURNING id,review_id,reviewer_id,decision,reason""",
        (review_id, reviewer.id, review["fingerprint"], decision, reason, CHECKLIST_VERSION),
    ).fetchone()
    state, label = {"approve": ("approved", "已批准，尚未向外部仓库交付"),
                    "return": ("waiting", "已退回，请补充交付说明后重新申请"),
                    "reject": ("cancelled", "已拒绝本次交付申请")}[decision]
    tx.execute("UPDATE tasks SET state=%s,reason=%s,output_id=%s,version=version+1 WHERE id=%s",
               (state, label, saved["id"] if decision == "approve" else None, current.task_id))
    events.record(tx, current.task_id, label, reviewer.id, reason or None, recipient_id=current.requester_id)
    cmd.record(tx, saved["id"], current.review_version, {"fingerprint": review["fingerprint"]})
    return Decision(**saved)


def check_approval(tx: Tx, decision_id: UUID, current: Candidate | None = None) -> ApprovalScope:
    """A cached candidate is only a comparison value. Re-read authority and evidence in this transaction."""
    record = tx.execute(
        """SELECT q.report_id FROM review_requests q JOIN review_decisions d
           ON d.review_id=q.id AND d.reviewer_id=q.reviewer_id AND d.fingerprint=q.fingerprint
           WHERE d.id=%s AND d.decision='approve'""", (decision_id,),
    ).fetchone()
    if not record:
        raise changed()
    row, note, live = _live(tx, record["report_id"])
    if ((current is not None and current != live) or decision_id != note["decision_id"]
            or not matches(row, note, live, approved=True)):
        raise changed()
    return ApprovalScope(**asdict(live), review_id=note["review_id"], decision_id=decision_id)
