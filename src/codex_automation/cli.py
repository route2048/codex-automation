"""Command line interface for codex-automation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from codex_automation.bootstrap.setup_writer import initialize_target, update_target
from codex_automation.config import load_config
from codex_automation.control_plane.approvals import approval_summary, record_approval_decision
from codex_automation.control_plane.dirty import auto_commit, dirty_status
from codex_automation.control_plane.heartbeat import run_once
from codex_automation.control_plane.legacy import legacy_summary, plan_legacy_revalidations
from codex_automation.control_plane.progress import ProgressRecorder
from codex_automation.control_plane.queue import queue_counts, read_queue
from codex_automation.control_plane.release import plan_release_workorder, release_summary
from codex_automation.control_plane.runners import dispatch_waiting_worker, refresh_runner_states
from codex_automation.doctor import run_doctor
from codex_automation.bootstrap.automation_importer import import_existing_automation
from codex_automation.git.worktree import prepare_worktree
from codex_automation.parity import evaluate_parity
from codex_automation.paths import automation_root, target_root
from codex_automation.registry import targets_payload
from codex_automation.control_plane.workers import worker_registry_summary, worker_runtime_truth_summary


def print_payload(payload: dict[str, Any], *, as_json: bool) -> None:
    """Print a command payload."""
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return
    print(payload["status"] if "status" in payload else payload["action"])


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI parser."""
    parser = argparse.ArgumentParser(prog="codex-automation")
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor_parser = subparsers.add_parser("doctor", help="Check local runtime prerequisites")
    doctor_parser.add_argument("--json", action="store_true", help="Print JSON")

    targets_parser = subparsers.add_parser("targets", help="List configured and legacy automation targets")
    targets_parser.add_argument("--json", action="store_true", help="Print JSON")

    init_parser = subparsers.add_parser("init", help="Initialize a target repo")
    init_parser.add_argument("target", help="Target repository path")
    init_parser.add_argument("--profile", default="balanced", help="Autonomy profile")
    init_parser.add_argument("--overwrite", action="store_true", help="Overwrite existing config")
    init_parser.add_argument("--json", action="store_true", help="Print JSON")

    run_parser = subparsers.add_parser("run-once", help="Run one heartbeat")
    run_parser.add_argument("target", help="Target repository path")
    run_parser.add_argument("--max-management-actions", type=int, help="Maximum short control-plane actions")
    run_parser.add_argument("--max-worker-dispatches", type=int, help="Maximum worker prompts to reserve")
    run_parser.add_argument("--max-discovery-dispatches", type=int, help="Maximum new discovery rounds to create")
    run_parser.add_argument("--allow-auto-commit", action="store_true", help="Allow profile-gated dirty auto-commit")
    run_parser.add_argument("--dry-run", action="store_true", help="Preview actions without writing prompts or commits")
    run_parser.add_argument("--operator-json", action="store_true", help="Attach human-oriented operator fields")
    run_parser.add_argument("--progress-jsonl", action="store_true", help="Emit phase progress JSONL to stderr")
    run_parser.add_argument("--json", action="store_true", help="Print JSON")

    update_parser = subparsers.add_parser("update", help="Regenerate target automation artifacts")
    update_parser.add_argument("target", help="Target repository path")
    update_parser.add_argument("--json", action="store_true", help="Print JSON")

    worktree_parser = subparsers.add_parser("prepare-worktree", help="Create or reuse an isolated Git worktree")
    worktree_parser.add_argument("target", help="Target repository path")
    worktree_parser.add_argument("--branch", default="codex/automation", help="Automation worktree branch")
    worktree_parser.add_argument("--json", action="store_true", help="Print JSON")

    import_parser = subparsers.add_parser("import-automation", help="Summarize an existing automation control plane")
    import_parser.add_argument("target", help="Target repository path")
    import_parser.add_argument("existing", help="Existing automation root")
    import_parser.add_argument("--json", action="store_true", help="Print JSON")

    parity_parser = subparsers.add_parser("evaluate-parity", help="Evaluate public-core parity with imported automation")
    parity_parser.add_argument("target", help="Target repository path")
    parity_parser.add_argument("--json", action="store_true", help="Print JSON")

    status_parser = subparsers.add_parser("status", help="Print target automation status")
    status_parser.add_argument("target", help="Target repository path")
    status_parser.add_argument("--json", action="store_true", help="Print JSON")

    auto_commit_parser = subparsers.add_parser("auto-commit", help="Classify or commit dirty target changes")
    auto_commit_parser.add_argument("target", help="Target repository path")
    auto_commit_parser.add_argument("--dry-run", action="store_true", help="Only classify dirty state")
    auto_commit_parser.add_argument("--json", action="store_true", help="Print JSON")

    workers_parser = subparsers.add_parser("workers", help="Print target worker registry summary")
    workers_parser.add_argument("target", help="Target repository path")
    workers_parser.add_argument("--json", action="store_true", help="Print JSON")

    dispatch_parser = subparsers.add_parser("dispatch-worker", help="Plan or start a Codex CLI runner for a waiting worker")
    dispatch_parser.add_argument("target", help="Target repository path")
    dispatch_parser.add_argument("--workorder-id", help="Specific workorder id to run")
    dispatch_parser.add_argument("--sandbox", default="read-only", help="Codex sandbox mode")
    dispatch_parser.add_argument("--approval-policy", default="never", help="Codex approval policy")
    dispatch_parser.add_argument("--execute", action="store_true", help="Actually start the detached Codex CLI runner")
    dispatch_parser.add_argument("--json", action="store_true", help="Print JSON")

    runners_parser = subparsers.add_parser("refresh-runners", help="Refresh detached runner state from PID/result evidence")
    runners_parser.add_argument("target", help="Target repository path")
    runners_parser.add_argument("--json", action="store_true", help="Print JSON")

    approvals_parser = subparsers.add_parser("approvals", help="Print approval package and inbox summary")
    approvals_parser.add_argument("target", help="Target repository path")
    approvals_parser.add_argument("--json", action="store_true", help="Print JSON")

    approve_parser = subparsers.add_parser("record-approval", help="Record an explicit approval package decision")
    approve_parser.add_argument("target", help="Target repository path")
    approve_parser.add_argument("package_id", help="Approval package id")
    approve_parser.add_argument("--decision", choices=["approved", "rejected"], required=True)
    approve_parser.add_argument("--decided-by", default="operator")
    approve_parser.add_argument("--message", required=True)
    approve_parser.add_argument("--json", action="store_true", help="Print JSON")

    release_parser = subparsers.add_parser("plan-release", help="Plan an approval-gated staging release workorder when eligible")
    release_parser.add_argument("target", help="Target repository path")
    release_parser.add_argument("--json", action="store_true", help="Print JSON")

    legacy_parser = subparsers.add_parser("plan-legacy", help="Plan imported legacy finding revalidation workorders")
    legacy_parser.add_argument("target", help="Target repository path")
    legacy_parser.add_argument("--limit", type=int, default=2, help="Maximum workorders to create")
    legacy_parser.add_argument("--json", action="store_true", help="Print JSON")
    return parser


def status_payload(root: Path) -> dict[str, Any]:
    """Build a target status payload."""
    config = load_config(root)
    items = read_queue(root)
    return {
        "status": "ok",
        "project": config["project"]["name"],
        "automation_root": str(automation_root(root).relative_to(root)),
        "counts": queue_counts(items),
        "worker_registry": worker_registry_summary(root),
        "worker_runtime_truth": worker_runtime_truth_summary(root),
        "approval_summary": approval_summary(root),
        "legacy_summary": legacy_summary(root),
        "release_summary": release_summary(root),
        "queue_items": len(items),
    }


def main(argv: list[str] | None = None) -> int:
    """Run the CLI."""
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.command == "doctor":
        payload = run_doctor()
        print_payload(payload, as_json=args.json)
        return 0 if payload["status"] == "ok" else 1
    if args.command == "targets":
        payload = targets_payload()
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "init":
        root = target_root(args.target)
        payload = initialize_target(root, profile=args.profile, overwrite=args.overwrite)
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "run-once":
        root = target_root(args.target)
        payload = run_once(
            root,
            max_management_actions=args.max_management_actions,
            max_worker_dispatches=args.max_worker_dispatches,
            max_discovery_dispatches=args.max_discovery_dispatches,
            allow_auto_commit=args.allow_auto_commit,
            dry_run=args.dry_run,
            operator_json=args.operator_json,
            progress=ProgressRecorder(emit_jsonl=args.progress_jsonl),
        )
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "update":
        root = target_root(args.target)
        payload = update_target(root)
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "prepare-worktree":
        root = target_root(args.target)
        payload = prepare_worktree(root, branch=args.branch)
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "import-automation":
        root = target_root(args.target)
        existing = Path(args.existing).expanduser().resolve()
        payload = import_existing_automation(root, existing)
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "evaluate-parity":
        root = target_root(args.target)
        payload = evaluate_parity(root)
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "status":
        root = target_root(args.target)
        payload = status_payload(root)
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "auto-commit":
        root = target_root(args.target)
        config = load_config(root)
        payload = auto_commit(root, config, dry_run=args.dry_run)
        if not args.dry_run and payload["status"] == "blocked_or_current":
            payload = {"status": "blocked_or_current", "auto_commit": dirty_status(root, config), "commits": []}
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "workers":
        root = target_root(args.target)
        payload = {"status": "ok", "worker_registry": worker_registry_summary(root)}
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "dispatch-worker":
        root = target_root(args.target)
        payload = dispatch_waiting_worker(
            root,
            workorder_id=args.workorder_id,
            sandbox=args.sandbox,
            approval_policy=args.approval_policy,
            execute=args.execute,
        )
        print_payload({"status": "dispatched" if args.execute else "planned", "runner": payload}, as_json=args.json)
        return 0
    if args.command == "refresh-runners":
        root = target_root(args.target)
        payload = {"status": "ok", "runner_refresh": refresh_runner_states(root)}
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "approvals":
        root = target_root(args.target)
        payload = {"status": "ok", "approval_summary": approval_summary(root)}
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "record-approval":
        root = target_root(args.target)
        payload = record_approval_decision(
            root,
            package_id=args.package_id,
            decision=args.decision,
            decided_by=args.decided_by,
            message=args.message,
        )
        print_payload({"status": "recorded", "decision": payload}, as_json=args.json)
        return 0
    if args.command == "plan-release":
        root = target_root(args.target)
        config = load_config(root)
        item = plan_release_workorder(root, config)
        payload = {"status": "planned" if item else "idle", "release_summary": release_summary(root), "item": item}
        print_payload(payload, as_json=args.json)
        return 0
    if args.command == "plan-legacy":
        root = target_root(args.target)
        config = load_config(root)
        items = plan_legacy_revalidations(root, config, limit=args.limit)
        payload = {"status": "planned" if items else "idle", "legacy_summary": legacy_summary(root), "items": items}
        print_payload(payload, as_json=args.json)
        return 0
    raise ValueError(f"unknown command: {args.command}")
