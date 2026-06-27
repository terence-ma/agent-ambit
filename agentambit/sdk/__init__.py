"""
agentambit.sdk
Lightweight agent-side SDK for reading and writing within declared namespaces.

Zero external dependencies. Fails silently if Ambit is unavailable.
Agents configure once at session start and then call ambit.set() / ambit.get().

Usage:
    from agentambit.sdk import ambit

    ambit.configure(agent_id="warren", session_id="run_abc", project_id="alpha")
    ambit.set("market-state/btc-thesis", "Bullish")
    value = ambit.get("market-state/btc-thesis")
    ambit.assert_scope("project-alpha-memory")
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any


class _Ambit:
    """
    Fail-silent agent-side Ambit client.

    Sends reads and writes to the Ambit HTTP API (default: http://127.0.0.1:19200).
    If the server is unavailable, operations silently return None / False.
    The agent never crashes due to missing Ambit infrastructure.

    Configuration via environment variables:
        AMBIT_URL        Base URL of the Ambit API server
        AMBIT_AGENT_ID   Agent ID for all operations
        AMBIT_SESSION_ID Session ID for contention window evaluation
        AMBIT_PROJECT_ID Project ID for isolated scope enforcement
        AMBIT_DISABLED   Set to "1" to disable all operations
    """

    def __init__(self) -> None:
        self._base_url = os.environ.get("AMBIT_URL", "http://127.0.0.1:19200")
        self._agent_id = os.environ.get("AMBIT_AGENT_ID", "")
        self._session_id = os.environ.get("AMBIT_SESSION_ID", "")
        self._project_id = os.environ.get("AMBIT_PROJECT_ID", "")
        self._disabled = os.environ.get("AMBIT_DISABLED", "0") == "1"

    def configure(
        self,
        agent_id: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        base_url: str | None = None,
        disabled: bool | None = None,
    ) -> None:
        """Override configuration at runtime."""
        if agent_id is not None:
            self._agent_id = agent_id
        if session_id is not None:
            self._session_id = session_id
        if project_id is not None:
            self._project_id = project_id
        if base_url is not None:
            self._base_url = base_url
        if disabled is not None:
            self._disabled = disabled

    def set(
        self,
        full_key: str,
        value: Any,
        agent_id: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        tags: list[str] | None = None,
    ) -> bool:
        """
        Write a value to a namespaced key.
        Returns True on success, False on failure or if blocked by policy.
        """
        return bool(self._request("POST", "/set", {
            "key": full_key,
            "value": value,
            "agent_id": agent_id or self._agent_id,
            "session_id": session_id or self._session_id,
            "project_id": project_id or self._project_id,
            "tags": tags or [],
            "timestamp": datetime.utcnow().isoformat(),
        }))

    def get(
        self,
        full_key: str,
        agent_id: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
    ) -> Any:
        """
        Read a value from a namespaced key.
        Returns None if the key does not exist, is expired, or is blocked by policy.
        """
        response = self._request("POST", "/get", {
            "key": full_key,
            "agent_id": agent_id or self._agent_id,
            "session_id": session_id or self._session_id,
            "project_id": project_id or self._project_id,
        })
        if response and "value" in response:
            return response["value"]
        return None

    def assert_scope(
        self,
        namespace: str,
        agent_id: str | None = None,
        project_id: str | None = None,
    ) -> bool:
        """
        Explicitly assert that the current agent is within scope for a namespace.
        Surfaces in the audit log. Returns True if in scope.
        """
        response = self._request("POST", "/assert-scope", {
            "namespace": namespace,
            "agent_id": agent_id or self._agent_id,
            "project_id": project_id or self._project_id,
            "session_id": self._session_id,
        })
        return bool(response and response.get("in_scope", False))

    def violations(
        self,
        namespace: str | None = None,
        since_hours: int = 24,
    ) -> list[dict]:
        """
        Retrieve recent violations visible to this agent.
        """
        response = self._request("POST", "/violations", {
            "namespace": namespace,
            "since_hours": since_hours,
            "agent_id": self._agent_id,
        })
        if response and "violations" in response:
            return response["violations"]
        return []

    def _request(self, method: str, path: str, payload: dict) -> dict | None:
        if self._disabled:
            return None
        try:
            data = json.dumps(payload).encode()
            req = urllib.request.Request(
                f"{self._base_url}{path}",
                data=data,
                headers={"Content-Type": "application/json"},
                method=method,
            )
            with urllib.request.urlopen(req, timeout=2) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, socket.timeout, OSError, json.JSONDecodeError):
            return None


# Module-level singleton
ambit = _Ambit()
