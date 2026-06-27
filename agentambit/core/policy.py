"""
agentambit.core.policy
Policy engine: contention detection (shared) and bleed detection (isolated).

This is the core differentiator. Every read and write passes through here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

from .schema import (
    Entry,
    NamespaceConfig,
    NamespacePolicy,
    OnViolation,
    ScopeBy,
    Session,
    Violation,
    ViolationType,
)


class PolicyEngine:
    """
    Evaluates reads and writes against declared namespace policies.
    Emits Violation objects when policies are breached.
    """

    def __init__(self, on_violation: Callable[[Violation], None] | None = None) -> None:
        self._on_violation = on_violation or (lambda v: None)

    # ------------------------------------------------------------------
    # Write evaluation
    # ------------------------------------------------------------------

    def evaluate_write(
        self,
        namespace_config: NamespaceConfig,
        key: str,
        new_value: object,
        agent_id: str,
        session_id: str,
        project_id: str,
        existing_entry: Entry | None,
    ) -> tuple[bool, Violation | None]:
        """
        Evaluate a proposed write against namespace policy.

        Returns (allowed, violation_or_none).
        For BLOCK policy, allowed=False means the write must be rejected.
        """
        if namespace_config.policy == NamespacePolicy.SHARED:
            return self._evaluate_shared_write(
                namespace_config, key, new_value, agent_id,
                session_id, project_id, existing_entry
            )
        # ISOLATED: writes are always allowed within own scope
        return True, None

    def _evaluate_shared_write(
        self,
        config: NamespaceConfig,
        key: str,
        new_value: object,
        agent_id: str,
        session_id: str,
        project_id: str,
        existing: Entry | None,
    ) -> tuple[bool, Violation | None]:
        if existing is None:
            return True, None  # First write — no contention possible

        # Check if last write was within the contention window
        window = timedelta(seconds=config.contention_window_sec)
        age = datetime.utcnow() - existing.written_at
        if age > window:
            return True, None  # Outside window — no contention

        # Same agent writing again — not contention
        if existing.agent_id == agent_id:
            return True, None

        # Different values written by different agents within the window — contention
        if existing.current_value != new_value:
            violation = Violation(
                violation_id="",
                violation_type=ViolationType.CONTENTION,
                namespace=config.name,
                key=key,
                policy=NamespacePolicy.SHARED,
                detected_at=datetime.utcnow(),
                detail={
                    "existing_value": existing.current_value,
                    "existing_agent": existing.agent_id,
                    "existing_written_at": existing.written_at.isoformat(),
                    "new_value": new_value,
                    "new_agent": agent_id,
                    "window_sec": config.contention_window_sec,
                    "age_sec": int(age.total_seconds()),
                },
            )
            self._on_violation(violation)
            allowed = config.on_contention != OnViolation.BLOCK
            return allowed, violation

        return True, None  # Same value — idempotent write, not contention

    # ------------------------------------------------------------------
    # Read evaluation
    # ------------------------------------------------------------------

    def evaluate_read(
        self,
        namespace_config: NamespaceConfig,
        key: str,
        agent_id: str,
        session_id: str,
        project_id: str,
        entry: Entry,
    ) -> tuple[bool, Violation | None]:
        """
        Evaluate a proposed read against namespace policy.

        Returns (allowed, violation_or_none).
        """
        if namespace_config.policy == NamespacePolicy.SHARED:
            # Shared: all declared agents can read
            if namespace_config.agents and agent_id not in namespace_config.agents:
                return self._undeclared_agent_violation(
                    namespace_config, key, agent_id, "read"
                )
            return True, None

        # ISOLATED: enforce scope boundary
        return self._evaluate_isolated_read(
            namespace_config, key, agent_id, session_id, project_id, entry
        )

    def _evaluate_isolated_read(
        self,
        config: NamespaceConfig,
        key: str,
        agent_id: str,
        session_id: str,
        project_id: str,
        entry: Entry,
    ) -> tuple[bool, Violation | None]:
        in_scope = self._in_scope(config, agent_id, session_id, project_id, entry)
        if in_scope:
            return True, None

        violation = Violation(
            violation_id="",
            violation_type=ViolationType.BLEED,
            namespace=config.name,
            key=key,
            policy=NamespacePolicy.ISOLATED,
            detected_at=datetime.utcnow(),
            detail={
                "entry_agent": entry.agent_id,
                "entry_project": entry.project_id,
                "entry_session": entry.session_id,
                "reader_agent": agent_id,
                "reader_project": project_id,
                "reader_session": session_id,
                "scope_by": config.scope_by.value,
            },
        )
        self._on_violation(violation)
        allowed = config.on_bleed != OnViolation.BLOCK
        return allowed, violation

    def _in_scope(
        self,
        config: NamespaceConfig,
        agent_id: str,
        session_id: str,
        project_id: str,
        entry: Entry,
    ) -> bool:
        """Determine if a read is within the declared isolated scope."""
        scope = config.scope_by
        if scope == ScopeBy.AGENT:
            return entry.agent_id == agent_id
        elif scope == ScopeBy.PROJECT:
            return entry.project_id == project_id
        elif scope == ScopeBy.SESSION:
            return entry.session_id == session_id
        return True

    def _undeclared_agent_violation(
        self,
        config: NamespaceConfig,
        key: str,
        agent_id: str,
        operation: str,
    ) -> tuple[bool, Violation]:
        violation = Violation(
            violation_id="",
            violation_type=ViolationType.BLEED,
            namespace=config.name,
            key=key,
            policy=config.policy,
            detected_at=datetime.utcnow(),
            detail={
                "agent_id": agent_id,
                "operation": operation,
                "declared_agents": config.agents,
                "reason": "agent not declared for this namespace",
            },
        )
        self._on_violation(violation)
        allowed = config.on_bleed != OnViolation.BLOCK
        return allowed, violation
