"""Read-only, head-specific GitHub observations with a fenced polling lease."""

from datetime import datetime
from uuid import uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from worklore.goals.scope import digest
from worklore.identity.accounts import Actor
from worklore.identity.session import lock_organization
from worklore.sources.content import SECRET
from worklore.sources.github import SourceDenied

from . import remote, service


def _label(name):
    if not isinstance(name, str) or not name.strip() or len(name) > 128 or SECRET.search(name):
        raise remote.Unavailable("incomplete")
    return name


def results(head, required, runs, statuses):
    checks = runs["check_runs"]
    states = statuses["statuses"]
    if (
        statuses["sha"] != head
        or not isinstance(checks, list)
        or not isinstance(states, list)
        or runs["total_count"] != len(checks)
        or statuses["total_count"] != len(states)
    ):
        raise remote.Unavailable("incomplete")
    observed = []
    for row in checks:
        if row["head_sha"] != head:
            continue
        result = row["conclusion"] if row["status"] == "completed" else "pending"
        outcome = "passed" if result == "success" else "pending"
        if result in ("failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"):
            outcome = "failed"
        observed.append(
            {"source": "check", "name": _label(row["name"]), "id": int(row["id"]), "state": outcome}
        )
    for row in states:
        state = {"success": "passed", "failure": "failed", "error": "failed"}.get(row["state"], "pending")
        observed.append(
            {"source": "status", "name": _label(row["context"]), "id": int(row["id"]), "state": state}
        )
    missing = sorted(set(required) - {r["name"] for r in observed})
    if not observed:
        ci = "none"
    elif (
        any(r["state"] == "failed" for r in observed)
        or states
        and statuses.get("state") in ("failure", "error")
    ):
        ci = "failed"
    elif missing:
        ci = "missing"
    elif (
        len(observed) < len(checks) + len(states)
        or any(r["state"] != "passed" for r in observed)
        or (states and statuses.get("state") != "success")
    ):
        ci = "pending"
    else:
        ci = "passed"
    return {
        "ci": ci,
        "missing": missing,
        "checks": sorted(observed, key=lambda r: (r["source"], r["name"], r["id"])),
    }


def reviews(head, items):
    if not isinstance(items, list):
        raise remote.Unavailable("incomplete")
    latest = {}
    for row in items:
        if row["commit_id"] != head or row["state"] not in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            continue
        user = int(row["user"]["id"])
        submitted = datetime.fromisoformat(row["submitted_at"])
        if submitted.tzinfo is None:
            raise remote.Unavailable("incomplete")
        previous = latest.get(user)
        if previous and (previous["submitted"], previous["id"]) >= (submitted.timestamp(), int(row["id"])):
            continue
        latest[user] = {
            "id": int(row["id"]),
            "submitted": submitted.timestamp(),
            "state": row["state"],
            "body_digest": digest(row.get("body") or ""),
        }
    decision = "waiting"
    if any(r["state"] == "CHANGES_REQUESTED" for r in latest.values()):
        decision = "changes_requested"
    elif any(r["state"] == "APPROVED" for r in latest.values()):
        decision = "approved"
    return {"review": decision, "reviews": sorted(latest.values(), key=lambda r: r["id"])}


def observe(ctx, guard=None):
    receipt = ctx.job["receipt"]
    head = receipt["sha"]
    number = receipt["number"]
    api = remote.GitHub(ctx, guard=guard)
    api.identity()
    pr = api.pull(number)
    if pr["head"]["sha"] != head:
        raise remote.Conflict("原 PR 的提交已变化")
    state = {"open": "open", "closed": "closed"}[pr["state"]]
    if pr.get("merged") is True and state == "closed":
        state = "merged"
    if state == "open" and pr["base"]["sha"] != ctx.snapshot["commit_sha"]:
        raise remote.Conflict("目标基准已变化")
    runs = api.request(f"/commits/{head}/check-runs", filter="latest", per_page=100)
    statuses = api.request(f"/commits/{head}/status", per_page=100)
    ci = results(head, ctx.policy.github.required_checks, runs, statuses)
    review = reviews(head, api.request(f"/pulls/{number}/reviews", per_page=100))
    watched = issues(ctx, api)
    # Fetch the PR again. A change across the reads invalidates the whole observation.
    end = api.pull(number)
    if any(pr.get(field) != end.get(field) for field in ("head", "base", "state", "merged")):
        raise remote.Unavailable("incomplete")
    return ci | review | {"pr": state, "issues": watched, "error": None}


def issues(ctx, api):
    issues = []
    for ref in ctx.goal.refs:
        if ref.kind != "issue":
            continue
        issue = int(ref.resource.rsplit("#", 1)[1])
        item = api.request(f"/issues/{issue}")
        if (
            item["number"] != issue
            or "pull_request" in item
            or item["repository_url"] != "https://api.github.com/repos/" + api.repo
        ):
            raise remote.Conflict("Issue 身份不匹配")
        issues.append(
            {
                "number": issue,
                "state": {"closed": "closed", "open": "open"}[item["state"]],
                "changed": item["updated_at"] != ref.revision,
                "version": _label(item["updated_at"]),
            }
        )
    return issues


def actionable(data):
    return data["pr"] == "open" and (data["ci"] == "failed" or data["review"] == "changes_requested")


def _claim(tx):
    job = tx.execute("""SELECT j.*,b.brief_id FROM development_jobs j
        JOIN baselines b ON b.id=j.baseline_id JOIN organizations o ON o.id=j.org_id
        WHERE j.next_sync<=clock_timestamp() AND j.running IS NULL AND j.destination='github'
          AND j.receipt IS NOT NULL AND j.state='delivered'
          AND (j.sync_id IS NULL OR j.sync_deadline<=clock_timestamp())
        ORDER BY j.next_sync LIMIT 1 FOR NO KEY UPDATE OF o,j SKIP LOCKED""").fetchone()
    if not job:
        return None
    owner = Actor(job["owner_id"], job["org_id"], "human", None)
    try:
        ctx = service.context(tx, owner, job["brief_id"])
        if not ctx.job or job["id"] != ctx.job["id"]:
            raise ValueError
    except (ValueError, HTTPException):
        tx.execute(
            """UPDATE development_jobs SET next_sync=NULL,sync_id=NULL,sync_deadline=NULL,
                      shared_id=NULL WHERE id=%s""",
            (job["id"],),
        )
        return None
    lease = uuid4()
    tx.execute(
        """UPDATE development_jobs SET sync_id=%s,sync_deadline=clock_timestamp()+interval '5 minutes'
            WHERE id=%s""",
        (lease, job["id"]),
    )
    return ctx, owner, lease


def _save(tx, ctx, data):
    j = ctx.job
    receipt = j["receipt"]
    fingerprint = digest([receipt["operation"], receipt["sha"], data])
    existing = tx.execute(
        """UPDATE development_feedback SET checked_at=clock_timestamp()
           WHERE job_id=%s AND id=%s AND fingerprint=%s RETURNING id""",
        (j["id"], j["feedback_id"], fingerprint),
    ).fetchone()
    if not existing:
        existing = tx.execute(
            """INSERT INTO development_feedback(job_id,operation,head_sha,payload,fingerprint)
             VALUES (%s,%s,%s,%s,%s) RETURNING id""",
            (j["id"], receipt["operation"], receipt["sha"], Jsonb(data), fingerprint),
        ).fetchone()
    interval = None
    if j["remote_options"]["poll"] and data["pr"] in ("open", "unknown") and data["error"] != "denied":
        interval = ctx.policy.github.poll_seconds
        if data["error"]:
            interval = max(interval, 900)
    tx.execute(
        """UPDATE development_jobs SET feedback_id=%s,
            shared_id=CASE WHEN shared_id=%s THEN shared_id END,
            next_sync=clock_timestamp()+make_interval(secs=>%s),
            sync_id=NULL,sync_deadline=NULL,version=version+%s WHERE id=%s""",
        (existing["id"], existing["id"], interval, int(j["feedback_id"] != existing["id"]), j["id"]),
    )


def run_once(transaction):
    with transaction() as tx:
        result = _claim(tx)
    if result is None:
        return False
    ctx, owner, lease = result

    def guard():
        try:
            with transaction() as tx:
                lock_organization(tx, owner.org_id)
                now = service.context(tx, owner, ctx.goal.brief_id)
                if (
                    not now.job
                    or now.job["sync_id"] != lease
                    or now.job["receipt"] != ctx.job["receipt"]
                    or not tx.execute(
                        "SELECT clock_timestamp()<%s AS active", (now.job["sync_deadline"],)
                    ).fetchone()["active"]
                ):
                    raise remote.Unavailable("denied")
        except (HTTPException, ValueError):
            raise remote.Unavailable("denied") from None

    error = None
    source_denied = False
    try:
        data = observe(ctx, guard)
    except SourceDenied:
        source_denied = True
        error = "denied"
    except remote.Conflict:
        error = "drift"
    except remote.Unavailable as exc:
        error = str(exc)
    except (KeyError, ValueError, TypeError, AttributeError, IndexError, OverflowError):
        error = "incomplete"
    if error:
        data = {
            "pr": "drift" if error == "drift" else "unknown",
            "ci": "unknown",
            "review": "unknown",
            "checks": [],
            "reviews": [],
            "issues": [],
            "missing": [],
            "error": error,
        }
    with transaction() as tx:
        lock_organization(tx, owner.org_id)
        try:
            now = service.context(tx, owner, ctx.goal.brief_id)
            if (
                not now.job
                or now.job["sync_id"] != lease
                or now.job["state"] != "delivered"
                or now.job["receipt"] != ctx.job["receipt"]
                or not tx.execute(
                    "SELECT clock_timestamp()<%s AS live", (now.job["sync_deadline"],)
                ).fetchone()["live"]
            ):
                return True
        except (ValueError, HTTPException):
            tx.execute(
                """UPDATE development_jobs SET next_sync=NULL,sync_id=NULL,sync_deadline=NULL,
                         shared_id=NULL WHERE id=%s AND sync_id=%s""",
                (ctx.job["id"], lease),
            )
            return True
        _save(tx, now, data)
        if source_denied:
            service.invalidate_source(tx, now)
    return True


def latest(tx, job):
    if not job or not job["feedback_id"] or not job["receipt"]:
        return None
    receipt = job["receipt"]
    row = tx.execute(
        """SELECT * FROM development_feedback WHERE job_id=%s AND id=%s
          AND operation=%s AND head_sha=%s""",
        (job["id"], job["feedback_id"], receipt["operation"], receipt["sha"]),
    ).fetchone()
    if not row or row["fingerprint"] != digest([receipt["operation"], receipt["sha"], row["payload"]]):
        raise HTTPException(409, "反馈依据与回执不匹配")
    return row


def can_repair(job, row):
    return bool(
        row
        and job["state"] == "delivered"
        and job["remote_options"]["repair"]
        and job["attempt"] < 2
        and actionable(row["payload"])
        and not any(i["changed"] for i in row["payload"]["issues"])
    )


def control(tx, ctx, actor, form):
    j = ctx.job
    if (
        j["destination"] != "github"
        or not j["receipt"]
        or j["state"] != "delivered"
        or actor.id != j["owner_id"]
    ):
        raise HTTPException(403, "仅本次负责人可处理已交付 PR 的反馈")
    if j["sync_id"]:
        raise HTTPException(409, "正在同步，请等待本次结果")
    if form.action == "sync":
        tx.execute("UPDATE development_jobs SET next_sync=clock_timestamp() WHERE id=%s", (j["id"],))
        return
    row = latest(tx, j)
    if not row or row["id"] != form.feedback_id:
        raise HTTPException(409, "反馈已更新，请刷新后复核")
    if form.action in ("share_summary", "withdraw_summary"):
        if form.action == "share_summary" and row["payload"]["error"]:
            raise HTTPException(409, "当前远端状态无法确认")
        tx.execute(
            "UPDATE development_jobs SET shared_id=%s,version=version+1 WHERE id=%s",
            (row["id"] if form.action == "share_summary" else None, j["id"]),
        )
        return
    if not can_repair(j, row) or form.confirm_scope != "yes" or SECRET.search(form.repair_note):
        raise HTTPException(409, "修复范围未确认、授权不足或需要重新确认目标")
    tx.execute(
        """UPDATE development_jobs SET state='develop',attempt=attempt+1,
        approval=NULL,candidate=NULL,stamp=NULL,parent_sha=%s,repair_origin=%s,repair_note=%s,
        next_sync=NULL,shared_id=NULL,version=version+1,updated_at=clock_timestamp(),
        reason='依据当前 PR 反馈在隔离副本内修复，远端仍保留原提交' WHERE id=%s""",
        (j["receipt"]["sha"], row["id"], form.repair_note.strip(), j["id"]),
    )


def summary(data):
    pr = {
        "open": "PR 待评审",
        "closed": "PR 已关闭",
        "merged": "PR 已合并",
        "unknown": "PR 状态未知",
        "drift": "PR 或目标版本已变化",
    }[data["pr"]]
    ci = {
        "passed": "CI 通过",
        "failed": "CI 未通过",
        "none": "当前提交没有检查",
        "missing": "缺少必需检查",
        "pending": "CI 待完成",
        "unknown": "CI 未知",
    }[data["ci"]]
    review = {
        "approved": "有评审通过记录",
        "changes_requested": "评审要求修改",
        "waiting": "等待评审结论",
        "unknown": "评审未知",
    }[data["review"]]
    return f"{pr} · {ci} · {review} · 发布未知"


def share_text(ctx, row):
    receipt = ctx.job["receipt"]
    return (
        f"目标 {str(ctx.goal.brief_id)[:8]} · 提交 {row['head_sha'][:12]} · PR #{receipt['number']} · "
        + summary(row["payload"])
    )


def diagnosis(data):
    if data["error"]:
        return {
            "denied": "缺少读取权限，请核对仓库及凭据。",
            "limited": "接口限流，请稍后再同步。",
            "drift": "PR、仓库或分支已变化，停止自动跟进。",
            "incomplete": "响应不完整，无法核实结果。",
        }.get(data["error"], "同步中断，请核对服务后重试。")
    if data["pr"] != "open":
        return "PR 已结束，停止自动跟进。"
    if any(i["changed"] for i in data["issues"]):
        return "Issue 已更新，请重新同步来源并确认目标。"
    if data["ci"] == "failed":
        return "请核对失败检查。环境异常交配置联系人，代码问题可按原验收项修复。"
    if data["review"] == "changes_requested":
        return "评审要求修改。新增要求需另行确认目标，原范围内可由负责人指定修复内容。"
    if data["ci"] != "passed":
        return "等待当前提交的所有必需检查完成。"
    return "当前检查通过，合并和发布仍需各自的回执。"


def shared(tx, viewer, project):
    from worklore.identity.policy import project_scope

    project_scope(tx, viewer.org_id, viewer.id, project)
    entries = []
    for r in tx.execute(
        """SELECT j.id,j.owner_id,b.brief_id FROM development_jobs j
        JOIN baselines b ON b.id=j.baseline_id
        WHERE j.org_id=%s AND b.project_id=%s AND j.shared_id=j.feedback_id AND j.state='delivered'
        ORDER BY j.updated_at DESC""",
        (viewer.org_id, project),
    ).fetchall():
        try:
            owner = Actor(r["owner_id"], viewer.org_id, "human", None)
            ctx = service.context(tx, owner, r["brief_id"])
            if not ctx.job or ctx.job["id"] != r["id"]:
                continue
            row = latest(tx, ctx.job)
            if row and not row["payload"]["error"]:
                entries.append({"id": row["id"], "time": row["observed_at"], "text": share_text(ctx, row)})
        except (HTTPException, ValueError):
            continue
    return entries
