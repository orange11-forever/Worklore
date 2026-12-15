"""Versioned, redacted, offline-readable evidence. Only the exporter touches SQL."""
import hmac
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt

from worklore.db import transaction

Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Member(Record):
    actor_id: UUID
    role: Literal["personal", "coordinator", "engineering", "testing"]


class Observation(Record):
    roster: list[Member]
    manual_substitution: bool | None = None
    manual_relays: NonNegativeInt | None = None
    control_ms: NonNegativeInt | None = None


class Call(Record):
    log_id: UUID
    task_id: UUID
    actor_id: UUID
    role: Literal["personal", "baseline", "plan", "implement", "prepare_checks", "verify", "notes"]
    alias: Literal["fast", "default", "reasoning"]
    model: Hash | None
    call_id: Hash | None
    elapsed_ms: NonNegativeInt | None
    tokens: NonNegativeInt | None
    inputs: list[Hash]
    output_id: UUID | None
    simulated: bool
    completed: bool


class Report(Record):
    id: UUID
    patch_id: UUID
    suite_id: UUID
    commit_sha: Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]
    passed: Annotated[int, Field(ge=0, le=4)]
    tests_passed: bool
    valid: bool
    known_defect: bool
    repaired_from: UUID | None


class Receipt(Record):
    id: UUID
    report_id: UUID | None
    notes_id: UUID | None
    pr_number: Annotated[int, Field(gt=0)] | None
    approved: bool
    simulated: bool


class Reuse(Record):
    baseline_id: UUID
    failed_id: UUID
    passed_id: UUID
    adopted: bool
    verified: bool | None
    live: bool
    call_ids: list[Hash]


class Event(Record):
    task_id: UUID
    event: str
    version: int


class EvidenceBundle(Record):
    org_id: UUID
    project_id: UUID
    scenario_id: UUID
    brief_id: UUID
    observation: Observation | None
    participants: list[Member]
    calls: list[Call]
    reports: list[Report]
    receipts: list[Receipt]
    reuse: list[Reuse]
    events: list[Event]
    metrics: dict[str, NonNegativeInt | None]

    @property
    def mode(self):
        if any(c.simulated for c in self.calls) or any(r.simulated for r in self.receipts):
            return "rehearsal"
        return "pilot" if self.calls else "incomplete"

    @property
    def missing(self):
        from worklore.pilot.preflight import issues

        return issues(self, rework=bool(self.reports and self.reports[0].known_defect and not self.receipts))

    @property
    def live_eligible(self):
        return not self.missing


def _observe(scenario_id):
    path = os.getenv("WORKLORE_PILOT_RECORD")
    if not path:
        return None
    try:
        data = json.loads(Path(path).read_bytes())
        row = data.get(str(scenario_id))
        return Observation.model_validate_json(json.dumps(row)) if row is not None else None
    except (AttributeError, OSError, ValueError, RecursionError):
        raise ValueError("试点人工记录不可用，请核对路径、场景编号和格式") from None


def _collect(project_id, scenario_id, dsn):
    from worklore.pilot.capture import capture

    try:
        with transaction(dsn) as tx:
            tx.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            base = tx.execute(
                """SELECT v.* FROM baselines v JOIN briefs b ON b.id=v.brief_id
                   WHERE v.id=%s AND b.workflow='wl128'""", (scenario_id,),
            ).fetchone()
            if not base or (project_id is not None and project_id != base["project_id"]):
                raise ValueError
            return capture(tx, base, _observe(scenario_id))
    except psycopg.Error:
        raise RuntimeError("无法读取试点数据，请检查数据库连接与迁移版本") from None
    except (ValueError, KeyError, TypeError):
        raise ValueError("找不到对应项目的基线，或证据记录格式有误") from None


def collect(project_id: UUID, scenario_id: UUID, *, dsn=None) -> EvidenceBundle:
    return _collect(UUID(str(project_id)), UUID(str(scenario_id)), dsn)


def export(scenario_id: UUID, *, dsn=None) -> Path:
    return write_evidence(_collect(None, UUID(str(scenario_id)), dsn))


def signing_key():
    key = os.getenv("WORKLORE_PILOT_SIGNING_KEY", "").strip()
    return key.encode() if len(key) >= 32 else None


def _signature(data: dict, key: bytes) -> str:
    payload = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return hmac.digest(key, payload, "sha256").hex()


def write_evidence(bundle: EvidenceBundle) -> Path:
    data = bundle.model_dump(mode="json")
    data.update(version=1, mode=bundle.mode, missing=bundle.missing, live_eligible=bundle.live_eligible)
    if key := signing_key():
        data["signature"] = _signature(data, key)
    path = Path("var/evidence") / str(bundle.scenario_id) / "summary.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
            json.dump(data, tmp, ensure_ascii=False, indent=2)
        Path(tmp.name).replace(path)
    except OSError:
        raise RuntimeError("写入试点证据失败，请检查本地目录权限") from None
    return path


def read_evidence(path: Path) -> EvidenceBundle:
    """Trust the configured exporter, never a submitted eligibility flag."""
    try:
        data = json.loads(path.read_bytes())
        key = signing_key()
        signature = data.pop("signature")
        if not key or not hmac.compare_digest(signature, _signature(data, key)) or data.pop("version") != 1:
            raise ValueError
        for name in ("missing", "live_eligible", "mode"):
            data.pop(name)
        return EvidenceBundle.model_validate_json(json.dumps(data))
    except (OSError, AttributeError, TypeError, ValueError, KeyError, RecursionError):
        raise ValueError("请检查试点证据路径、签名密钥、文件完整性和版本") from None
