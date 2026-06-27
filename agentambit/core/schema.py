"""
agentambit.core.schema
Core data model for Agent Ambit.

Primitives:
  NamespacePolicy  — shared (convergent) or isolated (scoped)
  Namespace        — declared with a policy, agents, and lifecycle rules
  Entry            — a keyed value with full attribution
  Violation        — a named policy breach event
  Session          — a bounded window for contention/bleed evaluation
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any
import uuid


class NamespacePolicy(str, Enum):
    SHARED = "shared"       # agents converge — contention detected
    ISOLATED = "isolated"   # agents stay separate — bleed detected


class ScopeBy(str, Enum):
    AGENT = "agent"
    PROJECT = "project"
    SESSION = "session"


class OnViolation(str, Enum):
    EMIT = "emit"     # record violation, allow operation
    BLOCK = "block"   # record violation, reject operation
    LOG = "log"       # log only, no structured violation record


class ViolationType(str, Enum):
    CONTENTION = "contention"   # two agents wrote conflicting values in shared namespace
    BLEED = "bleed"             # agent read value outside its declared scope


@dataclass
class NamespaceConfig:
    name: str
    policy: NamespacePolicy
    agents: list[str] = field(default_factory=list)         # declared agents for this namespace
    scope_by: ScopeBy = ScopeBy.AGENT                       # isolated mode: scope dimension
    contention_window_sec: int = 300                         # shared mode: conflict detection window
    on_contention: OnViolation = OnViolation.EMIT
    on_bleed: OnViolation = OnViolation.EMIT
    retention_days: int = 90
    tags: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, name: str, d: dict) -> "NamespaceConfig":
        policy = NamespacePolicy(d.get("policy", "shared"))
        scope_by = ScopeBy(d.get("scope_by", "agent"))
        on_contention = OnViolation(d.get("on_contention", "emit"))
        on_bleed = OnViolation(d.get("on_bleed", "emit"))
        return cls(
            name=name,
            policy=policy,
            agents=d.get("agents", []),
            scope_by=scope_by,
            contention_window_sec=int(d.get("contention_window_sec", 300)),
            on_contention=on_contention,
            on_bleed=on_bleed,
            retention_days=int(d.get("retention_days", 90)),
            tags=d.get("tags", []),
        )


@dataclass
class EntryVersion:
    version: int
    value: Any
    agent_id: str
    session_id: str
    project_id: str
    written_at: datetime

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "value": self.value,
            "agent_id": self.agent_id,
            "session_id": self.session_id,
            "project_id": self.project_id,
            "written_at": self.written_at.isoformat(),
        }


@dataclass
class Entry:
    """
    A keyed value in a namespace, with full attribution and version history.
    """
    key: str
    namespace: str
    policy: NamespacePolicy
    current_value: Any
    current_version: int
    agent_id: str           # last writer
    session_id: str
    project_id: str
    written_at: datetime
    history: list[EntryVersion] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    expires_at: datetime | None = None

    @property
    def full_key(self) -> str:
        return f"{self.namespace}/{self.key}"

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "namespace": self.namespace,
            "policy": self.policy.value,
            "current_value": self.current_value,
            "current_version": self.current_version,
            "agent_id": self.agent_id,
            "session_id": self.session_id,
            "project_id": self.project_id,
            "written_at": self.written_at.isoformat(),
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "tags": self.tags,
            "history": [v.to_dict() for v in self.history],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Entry":
        history = [
            EntryVersion(
                version=v["version"],
                value=v["value"],
                agent_id=v["agent_id"],
                session_id=v.get("session_id", ""),
                project_id=v.get("project_id", ""),
                written_at=datetime.fromisoformat(v["written_at"]),
            )
            for v in d.get("history", [])
        ]
        return cls(
            key=d["key"],
            namespace=d["namespace"],
            policy=NamespacePolicy(d["policy"]),
            current_value=d["current_value"],
            current_version=d["current_version"],
            agent_id=d["agent_id"],
            session_id=d.get("session_id", ""),
            project_id=d.get("project_id", ""),
            written_at=datetime.fromisoformat(d["written_at"]),
            expires_at=datetime.fromisoformat(d["expires_at"]) if d.get("expires_at") else None,
            tags=d.get("tags", []),
            history=history,
        )


@dataclass
class Violation:
    """
    A named policy breach. Emitted when contention or bleed is detected.
    """
    violation_id: str
    violation_type: ViolationType
    namespace: str
    key: str
    policy: NamespacePolicy
    detected_at: datetime
    detail: dict[str, Any] = field(default_factory=dict)
    resolved: bool = False

    def __post_init__(self):
        if not self.violation_id:
            self.violation_id = str(uuid.uuid4())[:12]

    def to_dict(self) -> dict:
        return {
            "violation_id": self.violation_id,
            "violation_type": self.violation_type.value,
            "namespace": self.namespace,
            "key": self.key,
            "policy": self.policy.value,
            "detected_at": self.detected_at.isoformat(),
            "detail": self.detail,
            "resolved": self.resolved,
        }

    def to_illuminator_event(self) -> dict:
        """Emit in Agent Illuminator gap_detected format."""
        return {
            "event_type": "gap_detected",
            "summary": f"Ambit violation [{self.violation_type.value}] {self.namespace}/{self.key}",
            "status": "fail",
            "detail": self.to_dict(),
            "tags": ["ambit", self.violation_type.value, self.namespace],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Violation":
        return cls(
            violation_id=d["violation_id"],
            violation_type=ViolationType(d["violation_type"]),
            namespace=d["namespace"],
            key=d["key"],
            policy=NamespacePolicy(d["policy"]),
            detected_at=datetime.fromisoformat(d["detected_at"]),
            detail=d.get("detail", {}),
            resolved=d.get("resolved", False),
        )


@dataclass
class Session:
    """
    A bounded execution window. Used for contention window evaluation
    and isolated scope enforcement.
    """
    session_id: str
    agent_id: str
    project_id: str
    started_at: datetime
    closed_at: datetime | None = None

    @property
    def is_active(self) -> bool:
        return self.closed_at is None

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "agent_id": self.agent_id,
            "project_id": self.project_id,
            "started_at": self.started_at.isoformat(),
            "closed_at": self.closed_at.isoformat() if self.closed_at else None,
        }
