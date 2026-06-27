"""
agentambit.cli
ambit — command-line interface for Agent Ambit.

Commands:
  init                Initialise workspace
  namespace create    Declare a namespace with a policy
  namespace list      List declared namespaces
  set                 Write a value
  get                 Read a value
  inspect             Show all entries in a namespace
  violations          List violations (optionally watch in real time)
  audit               Show audit log for a namespace
  expire              Expire old entries
  query               Query entries or violations (SQLite backend)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path


def _load_config(config_path: str) -> dict:
    path = Path(config_path)
    if not path.exists():
        return {}
    import yaml
    with open(path) as f:
        return yaml.safe_load(f) or {}


def _build_store(config: dict):
    from agentambit.storage import FileBackend, SQLiteBackend
    from agentambit.core.store import AmbitStore

    storage_cfg = config.get("storage", {})
    backend_type = storage_cfg.get("backend", "file")
    data_dir = storage_cfg.get("data_dir", ".ambit")

    if backend_type == "sqlite":
        db_path = storage_cfg.get("db_path", ".ambit/ambit.db")
        backend = SQLiteBackend(db_path, data_dir)
    else:
        backend = FileBackend(data_dir)

    return AmbitStore(backend, config)


def cmd_init(args):
    workspace = Path(args.workspace)
    data_dir = workspace / ".ambit"
    for sub in ["namespaces", "violations", "audit", "archive"]:
        (data_dir / sub).mkdir(parents=True, exist_ok=True)

    config_path = workspace / "ambit.yaml"
    if not config_path.exists():
        import yaml
        config_path.write_text(yaml.dump({
            "workspace": str(workspace),
            "storage": {
                "backend": "file",
                "data_dir": str(data_dir),
                "retention_days": 90,
                "on_expire": "archive",
            },
            "namespaces": {},
            "violations": {
                "output_dir": str(data_dir / "violations"),
                "illuminator_compatible": True,
            },
        }, default_flow_style=False), encoding="utf-8")
        print(f"Wrote config: {config_path}")

    print(f"Initialised workspace: {workspace}")
    print("  .ambit/namespaces/   — entry files")
    print("  .ambit/violations/   — violation records")
    print("  .ambit/audit/        — audit log (JSONL)")
    print("  .ambit/archive/      — expired entries")


def cmd_namespace_create(args):
    config = _load_config(args.config)
    store = _build_store(config)
    from agentambit.core.schema import NamespaceConfig, NamespacePolicy, ScopeBy, OnViolation

    ns_config = NamespaceConfig(
        name=args.name,
        policy=NamespacePolicy(args.policy),
        agents=args.agents.split(",") if args.agents else [],
        scope_by=ScopeBy(args.scope_by),
        contention_window_sec=args.contention_window,
        on_contention=OnViolation(args.on_contention),
        on_bleed=OnViolation(args.on_bleed),
    )
    store.declare_namespace(ns_config)
    print(f"Namespace '{args.name}' declared ({args.policy})")


def cmd_namespace_list(args):
    config = _load_config(args.config)
    store = _build_store(config)
    namespaces = store.list_namespaces()
    if not namespaces:
        print("No namespaces declared.")
        return
    print(f"{'Name':<25} {'Policy':<10} {'Agents':<30} {'Scope'}")
    print("-" * 75)
    for ns in namespaces:
        agents = ",".join(ns.agents) or "(all)"
        print(f"{ns.name:<25} {ns.policy.value:<10} {agents:<30} {ns.scope_by.value}")


def cmd_set(args):
    config = _load_config(args.config)
    store = _build_store(config)
    entry, violation = store.set(
        args.key, args.value,
        agent_id=args.agent,
        session_id=args.session or "",
        project_id=args.project or "",
    )
    print(f"Set {args.key} = {args.value!r} (v{entry.current_version})")
    if violation:
        print(f"  VIOLATION [{violation.violation_type.value}] detected — id: {violation.violation_id}")


def cmd_get(args):
    config = _load_config(args.config)
    store = _build_store(config)
    value, violation = store.get(
        args.key,
        agent_id=args.agent,
        session_id=args.session or "",
        project_id=args.project or "",
    )
    if value is None:
        print(f"{args.key}: (not found or expired)")
    else:
        print(f"{args.key} = {value!r}")
    if violation:
        print(f"  VIOLATION [{violation.violation_type.value}] detected — id: {violation.violation_id}")


def cmd_inspect(args):
    config = _load_config(args.config)
    store = _build_store(config)
    from agentambit.storage import FileBackend
    backend = store._storage
    # Walk namespace directory
    ns = args.namespace
    ns_dir = Path(config.get("storage", {}).get("data_dir", ".ambit")) / "namespaces" / ns
    if not ns_dir.exists():
        print(f"Namespace '{ns}' not found.")
        sys.exit(1)
    import yaml
    print(f"Namespace: {ns}")
    print(f"{'Key':<30} {'Value':<30} {'Agent':<15} {'Version':<8} {'Written'}")
    print("-" * 100)
    for fpath in sorted(ns_dir.glob("*.yaml")):
        if fpath.name == "_config.yaml":
            continue
        try:
            data = yaml.safe_load(fpath.read_text())
            val = str(data.get("current_value", ""))[:28]
            agent = data.get("agent_id", "")[:13]
            version = data.get("current_version", "")
            written = data.get("written_at", "")[:19]
            key = data.get("key", "")[:28]
            print(f"{key:<30} {val:<30} {agent:<15} {version:<8} {written}")
        except Exception:
            continue


def cmd_violations(args):
    config = _load_config(args.config)
    store = _build_store(config)

    since = datetime.utcnow() - timedelta(hours=args.since_hours) if args.since_hours else None

    def _print_violations():
        violations = store.get_violations(
            namespace=args.namespace,
            violation_type=args.type,
            since=since,
        )
        if not violations:
            print("No violations.")
            return
        for v in violations:
            resolved = "[resolved]" if v.resolved else ""
            print(f"[{v.violation_type.value.upper()}] {v.namespace}/{v.key} "
                  f"@ {v.detected_at.isoformat()[:19]} {resolved}")
            for k, val in v.detail.items():
                print(f"  {k}: {val}")
            print()

    if args.watch:
        print("Watching for violations (Ctrl+C to stop)...")
        while True:
            _print_violations()
            time.sleep(5)
    else:
        _print_violations()


def cmd_audit(args):
    config = _load_config(args.config)
    data_dir = Path(config.get("storage", {}).get("data_dir", ".ambit"))
    audit_dir = data_dir / "audit"
    since = datetime.utcnow() - timedelta(days=args.since_days)

    entries = []
    for fpath in sorted(audit_dir.glob("*.jsonl"), reverse=True):
        with open(fpath) as f:
            for line in f:
                try:
                    record = json.loads(line)
                    ts = datetime.fromisoformat(record["timestamp"])
                    if ts < since:
                        continue
                    if args.namespace and record.get("namespace") != args.namespace:
                        continue
                    entries.append(record)
                except Exception:
                    continue

    if not entries:
        print("No audit records found.")
        return

    print(f"{'Time':<20} {'Op':<6} {'Namespace':<20} {'Key':<20} {'Agent'}")
    print("-" * 80)
    for r in entries[:200]:
        t = r.get("timestamp", "")[:19]
        op = r.get("operation", "")[:5]
        ns = r.get("namespace", "")[:18]
        key = r.get("key", "")[:18]
        agent = r.get("agent_id", "")
        print(f"{t:<20} {op:<6} {ns:<20} {key:<20} {agent}")


def cmd_expire(args):
    config = _load_config(args.config)
    store = _build_store(config)
    storage_cfg = config.get("storage", {})
    on_expire = storage_cfg.get("on_expire", "archive")

    if args.dry_run:
        print(f"[dry-run] Would expire entries older than {args.older_than_days}d "
              f"in namespace {args.namespace or '(all)'}")
        return

    count = store.expire(
        namespace=args.namespace,
        older_than_days=args.older_than_days,
        on_expire=on_expire,
    )
    print(f"Expired {count} entries (action: {on_expire})")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="ambit",
        description="Agent Ambit — policy-enforced state and memory for agent teams",
    )
    parser.add_argument("--config", default="ambit.yaml")
    sub = parser.add_subparsers(dest="command")

    # init
    p = sub.add_parser("init", help="Initialise workspace")
    p.add_argument("--workspace", required=True)

    # namespace
    ns_p = sub.add_parser("namespace", help="Namespace management")
    ns_sub = ns_p.add_subparsers(dest="ns_command")

    p = ns_sub.add_parser("create", help="Declare a namespace")
    p.add_argument("name")
    p.add_argument("--policy", choices=["shared", "isolated"], required=True)
    p.add_argument("--agents", help="Comma-separated agent IDs")
    p.add_argument("--scope-by", dest="scope_by", default="agent",
                   choices=["agent", "project", "session"])
    p.add_argument("--contention-window", dest="contention_window", type=int, default=300)
    p.add_argument("--on-contention", dest="on_contention", default="emit",
                   choices=["emit", "block", "log"])
    p.add_argument("--on-bleed", dest="on_bleed", default="emit",
                   choices=["emit", "block", "log"])

    ns_sub.add_parser("list", help="List namespaces")

    # set
    p = sub.add_parser("set", help="Write a value")
    p.add_argument("key", help="namespace/key")
    p.add_argument("value")
    p.add_argument("--agent", required=True)
    p.add_argument("--session", default="")
    p.add_argument("--project", default="")

    # get
    p = sub.add_parser("get", help="Read a value")
    p.add_argument("key", help="namespace/key")
    p.add_argument("--agent", required=True)
    p.add_argument("--session", default="")
    p.add_argument("--project", default="")

    # inspect
    p = sub.add_parser("inspect", help="Show all entries in a namespace")
    p.add_argument("namespace")

    # violations
    p = sub.add_parser("violations", help="List violations")
    p.add_argument("--namespace")
    p.add_argument("--type", choices=["contention", "bleed"])
    p.add_argument("--since-hours", dest="since_hours", type=int, default=24)
    p.add_argument("--watch", action="store_true")

    # audit
    p = sub.add_parser("audit", help="Show audit log")
    p.add_argument("--namespace")
    p.add_argument("--since", dest="since_days", type=int, default=7)

    # expire
    p = sub.add_parser("expire", help="Expire old entries")
    p.add_argument("--namespace")
    p.add_argument("--older-than", dest="older_than_days", type=int, default=90)
    p.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()

    dispatch = {
        "init": cmd_init,
        "set": cmd_set,
        "get": cmd_get,
        "inspect": cmd_inspect,
        "violations": cmd_violations,
        "audit": cmd_audit,
        "expire": cmd_expire,
    }

    if args.command == "namespace":
        if args.ns_command == "create":
            cmd_namespace_create(args)
        elif args.ns_command == "list":
            cmd_namespace_list(args)
        else:
            ns_p.print_help()
    elif args.command in dispatch:
        dispatch[args.command](args)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
