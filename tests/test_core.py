"""
Tests for Agent Ambit core components.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from agentambit.core.schema import (
    Entry,
    EntryVersion,
    NamespaceConfig,
    NamespacePolicy,
    OnViolation,
    ScopeBy,
    Violation,
    ViolationType,
)
from agentambit.core.policy import PolicyEngine


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _shared_ns(name="market-state", window=300, on_contention=OnViolation.EMIT):
    return NamespaceConfig(
        name=name,
        policy=NamespacePolicy.SHARED,
        agents=["warren", "qin"],
        contention_window_sec=window,
        on_contention=on_contention,
    )


def _isolated_ns(name="project-memory", scope_by=ScopeBy.AGENT, on_bleed=OnViolation.EMIT):
    return NamespaceConfig(
        name=name,
        policy=NamespacePolicy.ISOLATED,
        agents=["warren", "qin"],
        scope_by=scope_by,
        on_bleed=on_bleed,
    )


def _entry(namespace="market-state", key="btc-thesis", value="Bullish",
           agent="warren", project="alpha", session="sess-1",
           written_at=None):
    return Entry(
        key=key,
        namespace=namespace,
        policy=NamespacePolicy.SHARED,
        current_value=value,
        current_version=1,
        agent_id=agent,
        session_id=session,
        project_id=project,
        written_at=written_at or datetime.utcnow(),
    )


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

class TestSchema:
    def test_entry_roundtrip(self):
        e = _entry()
        d = e.to_dict()
        restored = Entry.from_dict(d)
        assert restored.key == e.key
        assert restored.current_value == e.current_value
        assert restored.agent_id == e.agent_id
        assert restored.current_version == e.current_version

    def test_violation_to_illuminator_event(self):
        v = Violation(
            violation_id="test-id",
            violation_type=ViolationType.CONTENTION,
            namespace="market-state",
            key="btc-thesis",
            policy=NamespacePolicy.SHARED,
            detected_at=datetime.utcnow(),
            detail={"existing_agent": "warren", "new_agent": "qin"},
        )
        event = v.to_illuminator_event()
        assert event["event_type"] == "gap_detected"
        assert event["status"] == "fail"
        assert "ambit" in event["tags"]
        assert "contention" in event["tags"]

    def test_namespace_config_from_dict(self):
        d = {
            "policy": "shared",
            "agents": ["warren", "qin"],
            "contention_window_sec": 120,
            "on_contention": "block",
            "on_bleed": "emit",
        }
        config = NamespaceConfig.from_dict("test-ns", d)
        assert config.name == "test-ns"
        assert config.policy == NamespacePolicy.SHARED
        assert config.contention_window_sec == 120
        assert config.on_contention == OnViolation.BLOCK


# ---------------------------------------------------------------------------
# Policy engine — contention (shared)
# ---------------------------------------------------------------------------

class TestContenionDetection:
    def test_no_contention_first_write(self):
        violations = []
        engine = PolicyEngine(on_violation=violations.append)
        ns = _shared_ns()
        allowed, v = engine.evaluate_write(
            ns, "btc-thesis", "Bullish", "warren", "s1", "alpha", None
        )
        assert allowed
        assert v is None
        assert len(violations) == 0

    def test_no_contention_same_agent(self):
        violations = []
        engine = PolicyEngine(on_violation=violations.append)
        ns = _shared_ns()
        existing = _entry(value="Bullish", agent="warren")
        allowed, v = engine.evaluate_write(
            ns, "btc-thesis", "Bearish", "warren", "s2", "alpha", existing
        )
        assert allowed
        assert v is None

    def test_no_contention_same_value(self):
        violations = []
        engine = PolicyEngine(on_violation=violations.append)
        ns = _shared_ns()
        existing = _entry(value="Bullish", agent="warren")
        allowed, v = engine.evaluate_write(
            ns, "btc-thesis", "Bullish", "qin", "s2", "alpha", existing
        )
        assert allowed
        assert v is None

    def test_contention_different_agents_different_values(self):
        violations = []
        engine = PolicyEngine(on_violation=violations.append)
        ns = _shared_ns(window=300)
        existing = _entry(value="Bullish", agent="warren", written_at=datetime.utcnow())
        allowed, v = engine.evaluate_write(
            ns, "btc-thesis", "Bearish", "qin", "s2", "alpha", existing
        )
        assert allowed  # EMIT — allowed but violation recorded
        assert v is not None
        assert v.violation_type == ViolationType.CONTENTION
        assert len(violations) == 1

    def test_contention_blocked(self):
        violations = []
        engine = PolicyEngine(on_violation=violations.append)
        ns = _shared_ns(on_contention=OnViolation.BLOCK)
        existing = _entry(value="Bullish", agent="warren", written_at=datetime.utcnow())
        allowed, v = engine.evaluate_write(
            ns, "btc-thesis", "Bearish", "qin", "s2", "alpha", existing
        )
        assert not allowed
        assert v is not None

    def test_no_contention_outside_window(self):
        violations = []
        engine = PolicyEngine(on_violation=violations.append)
        ns = _shared_ns(window=60)
        old_time = datetime.utcnow() - timedelta(seconds=120)
        existing = _entry(value="Bullish", agent="warren", written_at=old_time)
        allowed, v = engine.evaluate_write(
            ns, "btc-thesis", "Bearish", "qin", "s2", "alpha", existing
        )
        assert allowed
        assert v is None


# ---------------------------------------------------------------------------
# Policy engine — bleed (isolated)
# ---------------------------------------------------------------------------

class TestBleedDetection:
    def test_no_bleed_same_agent(self):
        violations = []
        engine = PolicyEngine(on_violation=violations.append)
        ns = _isolated_ns(scope_by=ScopeBy.AGENT)
        existing = _entry(namespace="project-memory", agent="warren", project="alpha")
        existing.policy = NamespacePolicy.ISOLATED
        allowed, v = engine.evaluate_read(
            ns, "working-notes", "warren", "s1", "alpha", existing
        )
        assert allowed
        assert v is None

    def test_bleed_different_agent(self):
        violations = []
        engine = PolicyEngine(on_violation=violations.append)
        ns = _isolated_ns(scope_by=ScopeBy.AGENT)
        existing = _entry(namespace="project-memory", agent="warren", project="alpha")
        existing.policy = NamespacePolicy.ISOLATED
        allowed, v = engine.evaluate_read(
            ns, "working-notes", "qin", "s2", "alpha", existing
        )
        assert allowed  # EMIT — allowed but violation recorded
        assert v is not None
        assert v.violation_type == ViolationType.BLEED
        assert len(violations) == 1

    def test_bleed_blocked(self):
        violations = []
        engine = PolicyEngine(on_violation=violations.append)
        ns = _isolated_ns(scope_by=ScopeBy.AGENT, on_bleed=OnViolation.BLOCK)
        existing = _entry(namespace="project-memory", agent="warren")
        existing.policy = NamespacePolicy.ISOLATED
        allowed, v = engine.evaluate_read(
            ns, "working-notes", "qin", "s2", "alpha", existing
        )
        assert not allowed
        assert v is not None

    def test_no_bleed_project_scope_same_project(self):
        violations = []
        engine = PolicyEngine(on_violation=violations.append)
        ns = _isolated_ns(scope_by=ScopeBy.PROJECT)
        existing = _entry(namespace="project-memory", agent="warren", project="alpha")
        existing.policy = NamespacePolicy.ISOLATED
        allowed, v = engine.evaluate_read(
            ns, "notes", "qin", "s2", "alpha", existing  # same project
        )
        assert allowed
        assert v is None

    def test_bleed_project_scope_different_project(self):
        violations = []
        engine = PolicyEngine(on_violation=violations.append)
        ns = _isolated_ns(scope_by=ScopeBy.PROJECT)
        existing = _entry(namespace="project-memory", agent="warren", project="alpha")
        existing.policy = NamespacePolicy.ISOLATED
        allowed, v = engine.evaluate_read(
            ns, "notes", "qin", "s2", "beta", existing  # different project
        )
        assert allowed  # EMIT
        assert v is not None
        assert v.violation_type == ViolationType.BLEED


# ---------------------------------------------------------------------------
# Storage — file backend
# ---------------------------------------------------------------------------

class TestFileBackend:
    def test_save_and_load_entry(self, tmp_path):
        from agentambit.storage import FileBackend
        backend = FileBackend(str(tmp_path))
        # Create namespace dir
        (tmp_path / "namespaces" / "market-state").mkdir(parents=True)
        entry = _entry()
        backend.save_entry(entry)
        loaded = backend.load_entry("market-state", "btc-thesis")
        assert loaded is not None
        assert loaded.current_value == "Bullish"
        assert loaded.agent_id == "warren"

    def test_save_and_load_violation(self, tmp_path):
        from agentambit.storage import FileBackend
        backend = FileBackend(str(tmp_path))
        v = Violation(
            violation_id="test-abc",
            violation_type=ViolationType.CONTENTION,
            namespace="market-state",
            key="btc-thesis",
            policy=NamespacePolicy.SHARED,
            detected_at=datetime.utcnow(),
            detail={"existing_agent": "warren"},
        )
        backend.save_violation(v)
        violations = backend.load_violations()
        assert len(violations) == 1
        assert violations[0].violation_id == "test-abc"

    def test_expire_deletes_old_entry(self, tmp_path):
        from agentambit.storage import FileBackend
        backend = FileBackend(str(tmp_path))
        (tmp_path / "namespaces" / "market-state").mkdir(parents=True)
        old_entry = _entry(written_at=datetime.utcnow() - timedelta(days=100))
        backend.save_entry(old_entry)
        count = backend.expire_entries("market-state", older_than_days=30, on_expire="delete")
        assert count == 1
        assert backend.load_entry("market-state", "btc-thesis") is None

    def test_namespace_config_roundtrip(self, tmp_path):
        from agentambit.storage import FileBackend
        backend = FileBackend(str(tmp_path))
        config = _shared_ns()
        backend.save_namespace_config(config)
        configs = backend.load_namespace_configs()
        assert len(configs) == 1
        assert configs[0].name == "market-state"
        assert configs[0].policy == NamespacePolicy.SHARED


# ---------------------------------------------------------------------------
# SDK
# ---------------------------------------------------------------------------

class TestSDK:
    def test_sdk_fails_silently_when_no_server(self):
        from agentambit.sdk import _Ambit
        client = _Ambit()
        client.configure(base_url="http://127.0.0.1:19299")  # nothing listening
        # Should not raise
        result = client.set("market-state/btc-thesis", "Bullish", agent_id="warren")
        assert result is False
        value = client.get("market-state/btc-thesis", agent_id="qin")
        assert value is None

    def test_sdk_disabled(self):
        from agentambit.sdk import _Ambit
        client = _Ambit()
        client.configure(disabled=True)
        result = client.set("market-state/key", "value", agent_id="warren")
        assert result is False
