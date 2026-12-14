"""Read-only connectivity probes and an offline, two-scenario release verdict."""
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx2
import psycopg
from dotenv import load_dotenv

from worklore.db import transaction
from worklore.delivery.github import GitHub
from worklore.pilot.evidence import EvidenceBundle, signing_key
from worklore.tasks.graph import ROLES, TOOLS
from worklore.verification import runner

DUTIES = ROLES | {"personal": "personal", "baseline": "coordinator", "plan": "coordinator", "notes": "coordinator"}


@dataclass(frozen=True)
class Verdict:
    status: str
    reasons: list[str]


@dataclass(frozen=True)
class Blocker:
    code: str
    reason: str


def issues(bundle: EvidenceBundle, *, rework: bool) -> list[str]:
    problems = []
    if bundle.mode == "rehearsal":
        problems.append("存在模拟调用或模拟交付")
    observation = bundle.observation
    if not observation or observation.manual_substitution is None:
        problems.append("缺少冻结名单或人工替代声明")
    elif observation.manual_substitution:
        problems.append("存在人工替代")
    roster = observation.roster if observation else []
    if (len({p.actor_id for p in roster}) < 5 or
            len({p.actor_id for p in roster if p.role == "personal"}) < 2 or
            {p.role for p in roster} != set(DUTIES.values())):
        problems.append("缺少五个独立智能体的冻结名单")
    reports = bundle.reports
    call_errors, by_output = check_calls(bundle.calls, reports, [*roster, *bundle.participants])
    problems.extend(call_errors)
    if rework:
        if bundle.receipts:
            problems.append("隔离返工不得外部交付")
        if (len(reports) != 2 or not reports[0].known_defect or reports[0].passed != 3
                or reports[0].commit_sha == reports[1].commit_sha or reports[0].patch_id == reports[1].patch_id
                or reports[1].repaired_from != reports[0].id):
            problems.append("缺少已知缺陷定位、直接退回、修复和复验记录")
        elif not any(r.adopted and r.verified and r.live and r.baseline_id != bundle.scenario_id
                     and r.call_ids and len(set(r.call_ids)) == len(r.call_ids)
                     and not set(r.call_ids).intersection(c.call_id for c in bundle.calls)
                     and r.failed_id == reports[0].id and r.passed_id == reports[1].id for r in bundle.reuse):
            problems.append("缺少同项目其他负责人对返工经验的采纳和独立验证")
    else:
        receipt = bundle.receipts[0] if len(bundle.receipts) == 1 else None
        if (not receipt or not receipt.approved or not receipt.pr_number or not reports or
                receipt.report_id != reports[-1].id or receipt.notes_id not in by_output or
                by_output[receipt.notes_id].role != "notes"):
            problems.append("缺少绑定最终报告、交付说明和人工批准的唯一 PR")
    return problems


def check_calls(calls, reports, participants):
    problems = []
    needed = {(p.actor_id, p.role) for p in participants}
    needed.update((c.actor_id, DUTIES[c.role]) for c in calls)
    good = [c for c in calls if c.completed and c.output_id and c.inputs and c.model and c.call_id
            and c.elapsed_ms is not None and c.tokens is not None and not c.simulated]
    if any(c.simulated for c in calls) or len(good) != sum(c.completed for c in calls):
        problems.append("存在模拟调用或调用记录不完整")
    for key in ("log_id", "call_id", "output_id"):
        if len({getattr(c, key) for c in good}) != len(good):
            problems.append("调用或成果编号重复")
    for actor, role in sorted(needed - {(c.actor_id, DUTIES[c.role]) for c in good}):
        problems.append(f"{role} {actor} 缺少真实调用、用量、输入或关联成果")
    by_output = {c.output_id: c for c in good}
    if not {"baseline", "plan"} <= {c.role for c in good}:
        problems.append("缺少确认基线或分工提案的调用")
    if not reports or reports[-1].passed != 4 or not reports[-1].tests_passed:
        problems.append("缺少通过四项检查和回归用例的最终报告")
    for report in reports:
        dev, suite, tester = (by_output.get(ref) for ref in (report.patch_id, report.suite_id, report.id))
        if (not report.valid or not dev or not suite or not tester or
                (dev.role, suite.role, tester.role) != ("implement", "prepare_checks", "verify") or
                dev.actor_id in (suite.actor_id, tester.actor_id)):
            problems.append("实现、用例或独立检查与报告不匹配")
    return problems, by_output


def evaluate(standard: EvidenceBundle, rework: EvidenceBundle) -> Verdict:
    failures = []
    if (standard.org_id != rework.org_id or standard.project_id != rework.project_id
            or standard.scenario_id == rework.scenario_id or standard.brief_id == rework.brief_id):
        failures.append("需要同组织同项目的两个独立需求")
    followup = {ref for r in rework.reuse if r.adopted and r.live and r.verified for ref in r.call_ids}
    if {c.call_id for c in standard.calls if c.completed} & ({c.call_id for c in rework.calls if c.completed} | followup):
        failures.append("两个试验重复使用调用编号")
    for name, bundle in [("交付", standard), ("返工", rework)]:
        failures.extend(f"{name} · {problem}" for problem in issues(bundle, rework=bundle is rework))
    if failures:
        missing = any(not b.observation or b.observation.manual_substitution is None for b in (standard, rework))
        return Verdict("blocked" if missing and all(b.mode != "rehearsal" for b in (standard, rework))
                       else "failed", failures)
    return Verdict("passed", ["正常交付已核对唯一 PR 和人工批准", "独立返工、复验和后续采纳均通过"])


def _project(org, project):
    with transaction() as tx:
        tx.execute("SET TRANSACTION READ ONLY")
        rows = tx.execute(
            """SELECT r.role,r.actor_id,c.tools,c.model_alias,
                      EXISTS(SELECT 1 FROM actors assistant WHERE assistant.owner_id=a.id
                             AND assistant.org_id=a.org_id AND assistant.kind='personal'
                             AND assistant.is_default_assistant AND assistant.enabled) AS assistant
               FROM project_role_assignments r
               JOIN projects p ON p.id=r.project_id AND p.org_id=r.org_id AND NOT p.frozen
               JOIN actors a ON a.id=r.actor_id AND a.org_id=r.org_id AND a.enabled
               LEFT JOIN agent_configs c ON c.actor_id=a.id AND r.role=ANY(c.capabilities)
               LEFT JOIN org_memberships m ON m.actor_id=a.id AND m.org_id=a.org_id AND m.status='active'
               LEFT JOIN accounts u ON u.id=m.account_id AND u.enabled
               WHERE r.org_id=%s AND r.project_id=%s AND (a.kind='org_agent' OR u.id IS NOT NULL)""", (org, project),
        ).fetchall()
        repo = tx.execute(
            """SELECT r.* FROM project_repositories r JOIN projects p ON p.id=r.project_id
               WHERE r.project_id=%s AND p.org_id=%s""", (project, org),
        ).fetchone()
    return rows, repo


def _model(org, aliases):
    if not org:
        return False
    prefix = f"WORKLORE_MODEL_{org.hex.upper()}_"
    base = os.getenv(prefix + "BASE_URL", "").strip().rstrip("/")
    key = os.getenv(prefix + "API_KEY", "").strip()
    models = {os.getenv(prefix + name.upper(), "").strip() for name in aliases}
    try:
        url = urlsplit(base)
        local = url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not key or "" in models or (url.scheme != "https" and not local) or not url.hostname
                or url.username is not None or url.query or url.fragment):
            return False
        with httpx2.Client(timeout=10, trust_env=False, follow_redirects=False) as client:
            response = client.get(base + "/models", headers={"Authorization": f"Bearer {key}"})
            return response.status_code == 200 and models <= {m["id"] for m in response.json()["data"]}
    except (ValueError, KeyError, TypeError, RecursionError, httpx2.HTTPError, httpx2.InvalidURL, OSError):
        return False


def _runner():
    try:
        result = subprocess.run(["docker", "image", "inspect", runner.IMAGE, "--format",
                                 '{{.Id}} {{index .Config.Labels "wl.driver"}}'],
                                check=True, capture_output=True, timeout=5)
        image, stamp = result.stdout.decode().split()
        return re.fullmatch("sha256:[0-9a-f]{64}", image) and stamp == runner.driver_digest()
    except (subprocess.SubprocessError, ValueError, OSError):
        return False


def preflight() -> list[Blocker]:
    load_dotenv(Path.cwd() / ".env")
    blockers = []
    org = project = repo = None
    rows = []
    try:
        org = UUID(os.getenv("WORKLORE_CONNECTOR_ORG", ""))
        project = UUID(os.getenv("WORKLORE_CONNECTOR_PROJECT", ""))
        rows, repo = _project(org, project)
    except (ValueError, RuntimeError, psycopg.Error):
        blockers.append(Blocker("project", "请核对组织、项目 UUID、数据库和迁移版本"))
    available = [r for r in rows if r["role"] in TOOLS and TOOLS[r["role"]] <= set(r["tools"] or [])]
    humans = {r["actor_id"] for r in rows if r["assistant"] and r["role"] in {"owner", "technical", "collaborator"}}
    by_role = {role: {r["actor_id"] for r in available if r["role"] == role} for role in TOOLS}
    # A multi-role agent cannot occupy two seats in the five-role pilot.
    separate = any(by_role["coordinator"] - {dev, tester} for dev in by_role["engineering"]
                   for tester in by_role["testing"] if dev != tester)
    if (len(humans) < 2 or not separate
            or not {"owner", "technical", "reviewer"} <= {r["role"] for r in rows}):
        blockers.append(Blocker("roles", "请核对两位成员及助理、负责人、技术决策人、审核人和三个独立组织智能体的角色与工具"))
    if not _model(org, {"default"} | {r["model_alias"] for r in available}):
        blockers.append(Blocker("model", "无法确认组织模型凭据、模型别名或只读模型列表"))
    try:
        if not (org and project):
            raise ValueError
        remote = GitHub.from_env(org, project)
        sha = remote.preflight()
        if not repo or repo["base_sha"] != sha or any(
            repo[k] != getattr(remote, k) for k in ("repository", "work_branch", "target_branch")
        ):
            blockers.append(Blocker("base", "请核对已导入的测试仓库、基准和分支"))
    except (ValueError, RuntimeError):
        blockers.append(Blocker("repository", "无法确认项目测试仓库授权、目标分支或 PR 读取权限"))
    if not _runner():
        blockers.append(Blocker("runner", "无法确认 Docker 隔离镜像和检查程序版本"))
    if not signing_key():
        blockers.append(Blocker("signature", "请设置至少 32 个字符的独立试点证据签名密钥"))
    return blockers
