from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from worklore.identity.accounts import Actor


@dataclass(frozen=True)
class WriteRequest:
    actor: Actor
    command_id: UUID
    expected_version: int
    preview: str | None = None


@dataclass(frozen=True)
class EvidenceRef:
    id: UUID
    org_id: UUID
    project_id: UUID
    kind: str
    revision: str
    digest: str
    resource: str
    captured_at: datetime


@dataclass(frozen=True)
class GoalContext:
    brief_id: UUID
    baseline_id: UUID
    version: int
    org_id: UUID
    project_id: UUID
    goal: str
    checks: tuple[str, ...]
    refs: tuple[EvidenceRef, ...]
    agents: tuple[UUID, ...]
    scope_digest: str
    model_limit: int


@dataclass(frozen=True)
class GoalQuery:
    project_id: UUID
    mode: str
    text: str
    refs: tuple[UUID, ...]
    coordinator_id: UUID
    brief_id: UUID | None = None


@dataclass(frozen=True)
class GoalScope:
    agents: tuple[UUID, ...]
    model_limit: int = 48
