"""
agentambit.core.store
AmbitStore: the main interface for reading and writing entries,
declaring namespaces, and retrieving violations.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .policy import PolicyEngine
from .schema import (
    Entry,
    EntryVersion,
    NamespaceConfig,
    NamespacePolicy,
    Session,
    Violation,
)


class AmbitStore:
    """
    Main interface for Agent Ambit.

    Usage:
        store = AmbitStore(storage_backend, config)
        store.set("market-state/btc-thesis", "Bullish", agent_id="warren", ...)
        value = store.get("market-state/btc-thesis", agent_id="qin", ...)
        violations = store.get_violations()
    """

    def __init__(self, storage, config: dict) -> None:
        self._storage = storage
        self._config = config
        self._namespaces: dict[str, NamespaceConfig] = {}
        self._violations: list[Violation] = []
        self._policy = PolicyEngine(on_violation=self._record_violation)
        self._load_namespaces()

    # ------------------------------------------------------------------
    # Namespace management
    # ------------------------------------------------------------------

    def declare_namespace(self, config: NamespaceConfig) -> None:
        self._namespaces[config.name] = config
        self._storage.save_namespace_config(config)

    def get_namespace(self, name: str) -> NamespaceConfig | None:
        return self._namespaces.get(name)

    def list_namespaces(self) -> list[NamespaceConfig]:
        return list(self._namespaces.values())

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def set(
        self,
        full_key: str,
        value: Any,
        agent_id: str,
        session_id: str = "",
        project_id: str = "",
        tags: list[str] | None = None,
        expires_at: datetime | None = None,
    ) -> tuple[Entry, Violation | None]:
        """
        Write a value to a namespaced key.

        Returns (entry, violation_or_none).
        If the namespace policy is BLOCK and a violation occurs,
        raises PermissionError.
        """
        namespace, key = self._parse_key(full_key)
        ns_config = self._require_namespace(namespace)
        existing = self._storage.load_entry(namespace, key)

        allowed, violation = self._policy.evaluate_write(
            ns_config, key, value, agent_id, session_id, project_id, existing
        )

        if not allowed:
            raise PermissionError(
                f"Write to {full_key!r} blocked by {ns_config.policy.value} policy "
                f"({violation.violation_type.value if violation else 'unknown'})"
            )

        # Build new entry
        now = datetime.utcnow()
        if existing:
            history = existing.history + [
                EntryVersion(
                    version=existing.current_version,
                    value=existing.current_value,
                    agent_id=existing.agent_id,
                    session_id=existing.session_id,
                    project_id=existing.project_id,
                    written_at=existing.written_at,
                )
            ]
            new_version = existing.current_version + 1
        else:
            history = []
            new_version = 1

        entry = Entry(
            key=key,
            namespace=namespace,
            policy=ns_config.policy,
            current_value=value,
            current_version=new_version,
            agent_id=agent_id,
            session_id=session_id,
            project_id=project_id,
            written_at=now,
            history=history,
            tags=tags or [],
            expires_at=expires_at,
        )
        self._storage.save_entry(entry)
        self._storage.append_audit(namespace, key, "write", agent_id, session_id, project_id, now)
        return entry, violation

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def get(
        self,
        full_key: str,
        agent_id: str,
        session_id: str = "",
        project_id: str = "",
    ) -> tuple[Any, Violation | None]:
        """
        Read a value from a namespaced key.

        Returns (value, violation_or_none).
        Returns (None, None) if the key does not exist.
        If the namespace policy is BLOCK and a violation occurs,
        raises PermissionError.
        """
        namespace, key = self._parse_key(full_key)
        ns_config = self._require_namespace(namespace)
        entry = self._storage.load_entry(namespace, key)

        if entry is None:
            return None, None

        # Check expiry
        if entry.expires_at and datetime.utcnow() > entry.expires_at:
            self._storage.delete_entry(namespace, key)
            return None, None

        allowed, violation = self._policy.evaluate_read(
            ns_config, key, agent_id, session_id, project_id, entry
        )

        if not allowed:
            raise PermissionError(
                f"Read of {full_key!r} blocked by {ns_config.policy.value} policy "
                f"({violation.violation_type.value if violation else 'unknown'})"
            )

        self._storage.append_audit(namespace, key, "read", agent_id, session_id, project_id, datetime.utcnow())
        return entry.current_value, violation

    def get_entry(self, full_key: str) -> Entry | None:
        """Return the full Entry object including history."""
        namespace, key = self._parse_key(full_key)
        return self._storage.load_entry(namespace, key)

    # ------------------------------------------------------------------
    # Violations
    # ------------------------------------------------------------------

    def get_violations(
        self,
        namespace: str | None = None,
        violation_type: str | None = None,
        since: datetime | None = None,
    ) -> list[Violation]:
        violations = self._storage.load_violations()
        if namespace:
            violations = [v for v in violations if v.namespace == namespace]
        if violation_type:
            violations = [v for v in violations if v.violation_type.value == violation_type]
        if since:
            violations = [v for v in violations if v.detected_at >= since]
        return violations

    def resolve_violation(self, violation_id: str) -> bool:
        return self._storage.mark_violation_resolved(violation_id)

    # ------------------------------------------------------------------
    # Expiry / lifecycle
    # ------------------------------------------------------------------

    def expire(
        self,
        namespace: str | None = None,
        older_than_days: int | None = None,
        on_expire: str = "archive",
    ) -> int:
        return self._storage.expire_entries(namespace, older_than_days, on_expire)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _record_violation(self, violation: Violation) -> None:
        self._violations.append(violation)
        self._storage.save_violation(violation)

    def _parse_key(self, full_key: str) -> tuple[str, str]:
        parts = full_key.split("/", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise ValueError(
                f"Key must be in format 'namespace/key', got: {full_key!r}"
            )
        return parts[0], parts[1]

    def _require_namespace(self, name: str) -> NamespaceConfig:
        config = self._namespaces.get(name)
        if config is None:
            raise KeyError(
                f"Namespace {name!r} not declared. "
                f"Use `ambit namespace create {name} --policy shared|isolated` first."
            )
        return config

    def _load_namespaces(self) -> None:
        for config in self._storage.load_namespace_configs():
            self._namespaces[config.name] = config
