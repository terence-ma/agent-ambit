"""
agentambit.storage
Storage backends for Agent Ambit.

FileBackend  (default) — YAML files on disk, human-readable, git-friendly.
SQLiteBackend           — SQLite index for queryable history.
                          Entries are still written as YAML.
"""

from __future__ import annotations

import json
import sqlite3
from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from agentambit.core.schema import Entry, NamespaceConfig, Violation, ViolationType


# ---------------------------------------------------------------------------
# Abstract base
# ---------------------------------------------------------------------------

class StorageBackend(ABC):

    @abstractmethod
    def save_namespace_config(self, config: NamespaceConfig) -> None: ...

    @abstractmethod
    def load_namespace_configs(self) -> list[NamespaceConfig]: ...

    @abstractmethod
    def save_entry(self, entry: Entry) -> None: ...

    @abstractmethod
    def load_entry(self, namespace: str, key: str) -> Entry | None: ...

    @abstractmethod
    def delete_entry(self, namespace: str, key: str) -> None: ...

    @abstractmethod
    def save_violation(self, violation: Violation) -> None: ...

    @abstractmethod
    def load_violations(self) -> list[Violation]: ...

    @abstractmethod
    def mark_violation_resolved(self, violation_id: str) -> bool: ...

    @abstractmethod
    def append_audit(
        self,
        namespace: str,
        key: str,
        operation: str,
        agent_id: str,
        session_id: str,
        project_id: str,
        timestamp: datetime,
    ) -> None: ...

    @abstractmethod
    def expire_entries(
        self,
        namespace: str | None,
        older_than_days: int | None,
        on_expire: str,
    ) -> int: ...


# ---------------------------------------------------------------------------
# File backend
# ---------------------------------------------------------------------------

class FileBackend(StorageBackend):
    """
    YAML-based file storage.

    Layout:
        {data_dir}/
          namespaces/
            {namespace}/
              _config.yaml
              {key}.yaml
          violations/
            {violation_id}.yaml
          archive/
            {namespace}/
              {key}_{version}.yaml
          audit/
            {YYYY-MM-DD}.jsonl
    """

    def __init__(self, data_dir: str) -> None:
        self._root = Path(data_dir)
        self._ns_dir = self._root / "namespaces"
        self._violations_dir = self._root / "violations"
        self._archive_dir = self._root / "archive"
        self._audit_dir = self._root / "audit"
        for d in (self._ns_dir, self._violations_dir, self._archive_dir, self._audit_dir):
            d.mkdir(parents=True, exist_ok=True)

    # Namespace configs
    def save_namespace_config(self, config: NamespaceConfig) -> None:
        ns_dir = self._ns_dir / config.name
        ns_dir.mkdir(parents=True, exist_ok=True)
        data = {
            "name": config.name,
            "policy": config.policy.value,
            "agents": config.agents,
            "scope_by": config.scope_by.value,
            "contention_window_sec": config.contention_window_sec,
            "on_contention": config.on_contention.value,
            "on_bleed": config.on_bleed.value,
            "retention_days": config.retention_days,
            "tags": config.tags,
        }
        (ns_dir / "_config.yaml").write_text(yaml.dump(data), encoding="utf-8")

    def load_namespace_configs(self) -> list[NamespaceConfig]:
        configs = []
        for config_path in self._ns_dir.rglob("_config.yaml"):
            try:
                data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
                configs.append(NamespaceConfig.from_dict(data["name"], data))
            except Exception:
                continue
        return configs

    # Entries
    def save_entry(self, entry: Entry) -> None:
        ns_dir = self._ns_dir / entry.namespace
        ns_dir.mkdir(parents=True, exist_ok=True)
        fpath = ns_dir / f"{entry.key}.yaml"
        fpath.write_text(yaml.dump(entry.to_dict(), default_flow_style=False), encoding="utf-8")

    def load_entry(self, namespace: str, key: str) -> Entry | None:
        fpath = self._ns_dir / namespace / f"{key}.yaml"
        if not fpath.exists():
            return None
        try:
            data = yaml.safe_load(fpath.read_text(encoding="utf-8"))
            return Entry.from_dict(data)
        except Exception:
            return None

    def delete_entry(self, namespace: str, key: str) -> None:
        fpath = self._ns_dir / namespace / f"{key}.yaml"
        if fpath.exists():
            fpath.unlink()

    # Violations
    def save_violation(self, violation: Violation) -> None:
        self._violations_dir.mkdir(parents=True, exist_ok=True)
        fpath = self._violations_dir / f"{violation.violation_id}.yaml"
        fpath.write_text(yaml.dump(violation.to_dict(), default_flow_style=False), encoding="utf-8")

    def load_violations(self) -> list[Violation]:
        violations = []
        for fpath in self._violations_dir.glob("*.yaml"):
            try:
                data = yaml.safe_load(fpath.read_text(encoding="utf-8"))
                violations.append(Violation.from_dict(data))
            except Exception:
                continue
        return sorted(violations, key=lambda v: v.detected_at, reverse=True)

    def mark_violation_resolved(self, violation_id: str) -> bool:
        fpath = self._violations_dir / f"{violation_id}.yaml"
        if not fpath.exists():
            return False
        data = yaml.safe_load(fpath.read_text(encoding="utf-8"))
        data["resolved"] = True
        fpath.write_text(yaml.dump(data, default_flow_style=False), encoding="utf-8")
        return True

    # Audit
    def append_audit(self, namespace, key, operation, agent_id, session_id, project_id, timestamp):
        date_str = timestamp.strftime("%Y-%m-%d")
        audit_file = self._audit_dir / f"{date_str}.jsonl"
        record = json.dumps({
            "timestamp": timestamp.isoformat(),
            "namespace": namespace,
            "key": key,
            "operation": operation,
            "agent_id": agent_id,
            "session_id": session_id,
            "project_id": project_id,
        })
        with open(audit_file, "a", encoding="utf-8") as f:
            f.write(record + "\n")

    # Expiry
    def expire_entries(self, namespace, older_than_days, on_expire) -> int:
        count = 0
        cutoff = datetime.utcnow() - timedelta(days=older_than_days) if older_than_days else None
        search_dirs = []
        if namespace:
            ns_dir = self._ns_dir / namespace
            if ns_dir.exists():
                search_dirs.append(ns_dir)
        else:
            search_dirs = [d for d in self._ns_dir.iterdir() if d.is_dir()]

        for ns_dir in search_dirs:
            for fpath in ns_dir.glob("*.yaml"):
                if fpath.name == "_config.yaml":
                    continue
                try:
                    data = yaml.safe_load(fpath.read_text(encoding="utf-8"))
                    entry = Entry.from_dict(data)
                except Exception:
                    continue

                should_expire = False
                if entry.expires_at and datetime.utcnow() > entry.expires_at:
                    should_expire = True
                elif cutoff and entry.written_at < cutoff:
                    should_expire = True

                if should_expire:
                    if on_expire == "archive":
                        arch_dir = self._archive_dir / entry.namespace
                        arch_dir.mkdir(parents=True, exist_ok=True)
                        dest = arch_dir / f"{entry.key}_v{entry.current_version}.yaml"
                        fpath.rename(dest)
                    else:
                        fpath.unlink()
                    count += 1

        return count


# ---------------------------------------------------------------------------
# SQLite backend
# ---------------------------------------------------------------------------

class SQLiteBackend(StorageBackend):
    """
    SQLite-backed storage. Entries are still written as YAML via the embedded
    FileBackend. SQLite provides an additional index for querying.
    """

    def __init__(self, db_path: str, data_dir: str) -> None:
        self._file = FileBackend(data_dir)
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._init_schema()

    def save_namespace_config(self, config: NamespaceConfig) -> None:
        self._file.save_namespace_config(config)
        with self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO namespaces (name, policy, agents_json, config_json) VALUES (?,?,?,?)",
                (config.name, config.policy.value,
                 json.dumps(config.agents), json.dumps({"scope_by": config.scope_by.value}))
            )

    def load_namespace_configs(self) -> list[NamespaceConfig]:
        return self._file.load_namespace_configs()

    def save_entry(self, entry: Entry) -> None:
        self._file.save_entry(entry)
        with self._conn:
            self._conn.execute(
                """INSERT OR REPLACE INTO entries
                   (full_key, namespace, key, policy, agent_id, session_id,
                    project_id, written_at, current_version, expires_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (entry.full_key, entry.namespace, entry.key, entry.policy.value,
                 entry.agent_id, entry.session_id, entry.project_id,
                 entry.written_at.isoformat(), entry.current_version,
                 entry.expires_at.isoformat() if entry.expires_at else None)
            )

    def load_entry(self, namespace: str, key: str) -> Entry | None:
        return self._file.load_entry(namespace, key)

    def delete_entry(self, namespace: str, key: str) -> None:
        self._file.delete_entry(namespace, key)
        with self._conn:
            self._conn.execute("DELETE FROM entries WHERE namespace=? AND key=?", (namespace, key))

    def save_violation(self, violation: Violation) -> None:
        self._file.save_violation(violation)
        with self._conn:
            self._conn.execute(
                """INSERT OR IGNORE INTO violations
                   (violation_id, violation_type, namespace, key, policy, detected_at, resolved)
                   VALUES (?,?,?,?,?,?,?)""",
                (violation.violation_id, violation.violation_type.value,
                 violation.namespace, violation.key, violation.policy.value,
                 violation.detected_at.isoformat(), 0)
            )

    def load_violations(self) -> list[Violation]:
        return self._file.load_violations()

    def mark_violation_resolved(self, violation_id: str) -> bool:
        result = self._file.mark_violation_resolved(violation_id)
        if result:
            with self._conn:
                self._conn.execute(
                    "UPDATE violations SET resolved=1 WHERE violation_id=?", (violation_id,)
                )
        return result

    def append_audit(self, *args, **kwargs):
        self._file.append_audit(*args, **kwargs)

    def expire_entries(self, namespace, older_than_days, on_expire) -> int:
        count = self._file.expire_entries(namespace, older_than_days, on_expire)
        if namespace:
            with self._conn:
                self._conn.execute("DELETE FROM entries WHERE namespace=?", (namespace,))
        return count

    def query_entries(
        self,
        namespace: str | None = None,
        agent_id: str | None = None,
        policy: str | None = None,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[dict]:
        clauses, params = [], []
        if namespace:
            clauses.append("namespace=?"); params.append(namespace)
        if agent_id:
            clauses.append("agent_id=?"); params.append(agent_id)
        if policy:
            clauses.append("policy=?"); params.append(policy)
        if since:
            clauses.append("written_at>=?"); params.append(since.isoformat())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        cur = self._conn.execute(
            f"SELECT * FROM entries {where} ORDER BY written_at DESC LIMIT ?", params
        )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    def query_violations(
        self,
        namespace: str | None = None,
        violation_type: str | None = None,
        resolved: bool | None = None,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[dict]:
        clauses, params = [], []
        if namespace:
            clauses.append("namespace=?"); params.append(namespace)
        if violation_type:
            clauses.append("violation_type=?"); params.append(violation_type)
        if resolved is not None:
            clauses.append("resolved=?"); params.append(1 if resolved else 0)
        if since:
            clauses.append("detected_at>=?"); params.append(since.isoformat())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        cur = self._conn.execute(
            f"SELECT * FROM violations {where} ORDER BY detected_at DESC LIMIT ?", params
        )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript("""
                CREATE TABLE IF NOT EXISTS namespaces (
                    name TEXT PRIMARY KEY,
                    policy TEXT,
                    agents_json TEXT,
                    config_json TEXT
                );
                CREATE TABLE IF NOT EXISTS entries (
                    full_key TEXT PRIMARY KEY,
                    namespace TEXT,
                    key TEXT,
                    policy TEXT,
                    agent_id TEXT,
                    session_id TEXT,
                    project_id TEXT,
                    written_at TEXT,
                    current_version INTEGER,
                    expires_at TEXT
                );
                CREATE TABLE IF NOT EXISTS violations (
                    violation_id TEXT PRIMARY KEY,
                    violation_type TEXT,
                    namespace TEXT,
                    key TEXT,
                    policy TEXT,
                    detected_at TEXT,
                    resolved INTEGER DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_entries_ns ON entries(namespace);
                CREATE INDEX IF NOT EXISTS idx_entries_agent ON entries(agent_id);
                CREATE INDEX IF NOT EXISTS idx_violations_ns ON violations(namespace);
                CREATE INDEX IF NOT EXISTS idx_violations_type ON violations(violation_type);
            """)
