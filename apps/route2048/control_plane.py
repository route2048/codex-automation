#!/usr/bin/env python3
"""Operate the route2048 automation control plane."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import importlib.util
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


CONTROL_ROOT = Path(__file__).resolve().parent
WORKSPACE_ROOT = CONTROL_ROOT.parents[2]
AUTOMATION_ROOT = CONTROL_ROOT.parents[1]
PRODUCT_ROOT = AUTOMATION_ROOT / ".worktrees" / "route2048"
CANONICAL_PRODUCT_ROOT = WORKSPACE_ROOT / "apps" / "route2048"
PRODUCT_WORKTREE_BRANCH = "codex/automation-route2048"
STATE_PATH = CONTROL_ROOT / "state.json"
QUEUE_PATH = CONTROL_ROOT / "queue.jsonl"
WORKERS_PATH = CONTROL_ROOT / "workers" / "registry.json"
WORKORDERS_ROOT = CONTROL_ROOT / "workorders"
REPORTS_ROOT = CONTROL_ROOT / "reports"
NOTIFICATION_STATE_PATH = CONTROL_ROOT / "notification_state.json"
CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser()
CODEX_STATE_DB_PATH = CODEX_HOME / "state_5.sqlite"
CODEX_SESSION_INDEX_PATH = CODEX_HOME / "session_index.jsonl"
LEGACY_FINDINGS_ROOT = PRODUCT_ROOT / "reports" / "autonomous-audit" / "findings"
OPSCTL_PATH = PRODUCT_ROOT / "deploy" / "ops" / "tools" / "opsctl.py"
DEPLOYCTL_PATH = WORKSPACE_ROOT / "deploy" / "scripts" / "deployctl.py"
WORKSPACE_DEPLOYCTL_RUNNER = (
    CODEX_HOME
    / "local-marketplaces"
    / "workspace-tools"
    / "plugins"
    / "workspace-deploy"
    / "scripts"
    / "deployctl_runner.py"
)
RELEASE_OWNER_AREA = "release"
RELEASE_ENV_CONFIG = {
    "staging": {
        "source_branch": "develop",
        "target_branch": "staging",
        "release_ref": "staging",
        "base_url": "https://staging.20020911.com",
        "api_url": "https://api.staging.20020911.com",
        "payments_api_url": "https://api.payments.staging.20020911.com",
        "orchestrator_url": "https://orchestrator.staging.20020911.com",
    },
    "prod": {
        "source_branch": "staging",
        "target_branch": "master",
        "release_ref": "master",
        "base_url": "https://route2048.com",
        "api_url": "https://api.route2048.com",
        "payments_api_url": "https://api.payments.route2048.com",
        "orchestrator_url": "https://orchestrator.route2048.com",
    },
}
WORKER_DONE_PREFIX = "CODEX_WORKER_TURN_COMPLETE:"
WORKER_SESSION_RE = re.compile(r"codex resume ([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
ANSI_RE = re.compile(
    r"\x1b\][^\x07]*(?:\x07|\x1b\\)"
    r"|\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b[()][A-Za-z0-9]"
    r"|\x1b[=>78]"
)
LEGACY_STATUS_ORDER = ("open", "done", "accepted", "rejected")
IMPORT_BUCKET_ORDER = (
    "approval_needed",
    "worker_revalidate_low",
    "worker_revalidate_medium",
    "worker_revalidate_other",
    "legacy_done_superseded",
)
DISPATCHABLE_BUCKETS = ("worker_revalidate_low", "worker_revalidate_medium")
RESULT_STATUS_TO_QUEUE_STATUS = {
    "approval_required": "needs_user",
    "failed": "failed",
    "needs_more_investigation": "needs_more_investigation",
    "safe_fix_candidate": "reviewed",
    "staging_deploy_blocked": "needs_user",
    "staging_deployed": "deployed",
    "stale_or_invalid": "close_candidate",
    "still_valid": "reviewed",
}
RESULT_RECOMMENDATIONS = {
    "approval_required",
    "ask_user",
    "close_candidate",
    "deployed",
    "fix_with_worker",
    "more_investigation",
    "no_action",
    "retry_deploy",
    "safe_fix_candidate",
}
RESULT_NEXT_ACTIONS = {"ask_user", "close_candidate", "fix_with_worker", "monitor", "no_action", "requeue_investigation", "retry_deploy"}
RESULT_RISKS = {"low", "medium", "high", "unknown"}
APPROVAL_OWNER_TERMS = {
    "auth",
    "security",
    "payments",
    "payment",
    "billing",
    "deploy",
}
APPROVAL_TEXT_TERMS = (
    "auth",
    "security",
    "payment",
    "billing",
    "deploy",
    "provider",
    "provider state",
    "db schema",
    "migration",
    "secret",
    "dependency update",
    "dependency",
    "destructive",
    "broad refactor",
    "cross-service",
    "ambiguous",
    "user experience",
    "fly",
)
SERVICE_OWNER_AREAS = {
    "auth",
    "client",
    "deploy",
    "docs",
    "git",
    "main",
    "ops",
    "payments",
    "runtime",
    "security",
}


def read_json(path: Path) -> Any:
    """Read a JSON file."""

    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: Any) -> None:
    """Write JSON atomically enough for this local control plane."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as tmp_file:
        tmp_file.write(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        tmp_path = Path(tmp_file.name)
    tmp_path.replace(path)


def read_queue() -> list[dict[str, Any]]:
    """Read queue items from JSON Lines."""

    items: list[dict[str, Any]] = []
    if not QUEUE_PATH.exists():
        return items
    for line_number, line in enumerate(QUEUE_PATH.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"invalid queue json on line {line_number}: {exc}") from exc
        if not isinstance(item, dict):
            raise SystemExit(f"queue line {line_number} must be a JSON object")
        items.append(item)
    return items


def write_queue(items: list[dict[str, Any]]) -> None:
    """Write queue items as JSON Lines."""

    QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=QUEUE_PATH.parent, prefix=f".{QUEUE_PATH.name}.", suffix=".tmp", delete=False) as tmp_file:
        for item in items:
            tmp_file.write(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n")
        tmp_path = Path(tmp_file.name)
    tmp_path.replace(QUEUE_PATH)


def workspace_relative(path: Path) -> str:
    """Return a workspace-relative path when possible."""

    try:
        return str(path.relative_to(WORKSPACE_ROOT))
    except ValueError:
        return str(path)


def write_text(path: Path, text: str) -> None:
    """Write UTF-8 text atomically."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as tmp_file:
        tmp_file.write(text)
        tmp_path = Path(tmp_file.name)
    tmp_path.replace(path)


def read_text(path: Path) -> str:
    """Read UTF-8 text."""

    return path.read_text(encoding="utf-8")


def now_iso() -> str:
    """Return the current local timestamp in ISO-8601 format."""

    return dt.datetime.now().astimezone().replace(microsecond=0).isoformat()


def compact_digest(value: str) -> str:
    """Return a short stable digest for registry audit fields."""

    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def compact_display_fragment(value: str, *, limit: int = 48) -> str:
    """Return a short readable fragment for worker display names."""

    text = re.sub(r"\s+", " ", value.replace("`", "")).strip()
    if not text:
        return "manual task"
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def display_name_for_owner(owner_area: str, title: str = "") -> str:
    """Return a stable human-readable worker display name."""

    owner = compact_display_fragment(owner_area, limit=24)
    fragment = compact_display_fragment(title, limit=48)
    if title:
        return f"route2048 / worker: {owner} / {fragment}"
    return f"route2048 / worker: {owner}"


def display_name_for_item(item: dict[str, Any]) -> str:
    """Return the display name for a queue item or workorder."""

    owner_area = str(item.get("dispatch_owner_area") or item.get("owner_area") or "unknown")
    title = str(item.get("title") or item.get("id") or "")
    return display_name_for_owner(owner_area, title)


def run_timestamp() -> str:
    """Return a compact local timestamp for report filenames."""

    return dt.datetime.now().astimezone().strftime("%H%M%S")


def dated_child(root: Path, filename: str) -> Path:
    """Return a dated path under a control-plane artifact root."""

    today = dt.datetime.now().astimezone()
    return root / today.strftime("%Y") / today.strftime("%m") / today.strftime("%d") / filename


def load_workers() -> dict[str, Any]:
    """Load and validate the worker registry."""

    workers = read_json(WORKERS_PATH)
    if not isinstance(workers, dict):
        raise SystemExit("workers/registry.json must be a JSON object")
    if "workers" not in workers:
        workers["workers"] = []
    if not isinstance(workers["workers"], list):
        raise SystemExit("workers/registry.json field `workers` must be a list")
    return workers


def find_active_worker(workers: dict[str, Any], owner_area: str) -> dict[str, Any] | None:
    """Find an active worker for an owner area."""

    for worker in workers["workers"]:
        if worker.get("status") == "active" and worker.get("owner_area") == owner_area:
            return worker
    return None


def find_worker_by_session(workers: dict[str, Any], session_id: str) -> dict[str, Any] | None:
    """Find a worker by session id."""

    for worker in workers["workers"]:
        if worker.get("session_id") == session_id:
            return worker
    return None


def command_display(argv: list[str]) -> str:
    """Format a command for logs without shell execution."""

    return " ".join(shlex.quote(arg) for arg in argv)


def run_process_text(argv: list[str], *, cwd: Path) -> str:
    """Run a local read-only process and return stdout."""

    completed = subprocess.run(argv, cwd=cwd, text=True, capture_output=True, check=False)
    if completed.returncode != 0:
        message = completed.stderr.strip() or completed.stdout.strip() or f"exit status {completed.returncode}"
        raise SystemExit(f"{command_display(argv)} failed in {workspace_relative(cwd)}: {message}")
    return completed.stdout.strip()


def git_text(*args: str, cwd: Path = CANONICAL_PRODUCT_ROOT) -> str:
    """Run git and return stdout."""

    return run_process_text(["git", *args], cwd=cwd)


def git_status_lines(cwd: Path) -> list[str]:
    """Return porcelain status lines for a git worktree."""

    output = git_text("status", "--porcelain=v1", "--untracked-files=all", cwd=cwd)
    return [line for line in output.splitlines() if line.strip()]


def git_branch(cwd: Path) -> str:
    """Return the current branch name for a git worktree."""

    return git_text("branch", "--show-current", cwd=cwd)


def git_rev(ref: str, *, cwd: Path = CANONICAL_PRODUCT_ROOT) -> str:
    """Resolve a git ref to a commit SHA."""

    return git_text("rev-parse", ref, cwd=cwd)


def git_left_right(left_ref: str, right_ref: str, *, cwd: Path = CANONICAL_PRODUCT_ROOT) -> tuple[int, int]:
    """Return left-only and right-only commit counts for two refs."""

    output = git_text("rev-list", "--left-right", "--count", f"{left_ref}...{right_ref}", cwd=cwd)
    parts = output.split()
    if len(parts) != 2:
        raise SystemExit(f"unexpected git rev-list output for {left_ref}...{right_ref}: {output}")
    return int(parts[0]), int(parts[1])


def deploy_runner_command(env: str, *deploy_args: str) -> str:
    """Return the explicit workspace-deploy runner command for release workers."""

    return command_display(
        [
            "python3",
            str(WORKSPACE_DEPLOYCTL_RUNNER),
            "--workspace",
            str(WORKSPACE_ROOT),
            "--app",
            "route2048",
            "--env",
            env,
            *deploy_args,
        ]
    )


def product_worktree_status(source_branch: str = "develop") -> dict[str, Any]:
    """Return whether the automation product worktree is current and syncable."""

    status: dict[str, Any] = {
        "ok": True,
        "source_branch": source_branch,
        "expected_product_branch": PRODUCT_WORKTREE_BRANCH,
        "canonical_product_root": workspace_relative(CANONICAL_PRODUCT_ROOT),
        "product_root": workspace_relative(PRODUCT_ROOT),
        "candidate": False,
        "syncable": False,
        "blocked": False,
        "blockers": [],
        "canonical_dirty_files": [],
        "product_dirty_files": [],
    }
    if not CANONICAL_PRODUCT_ROOT.exists():
        status["blocked"] = True
        status["blockers"].append(f"canonical product root missing: {workspace_relative(CANONICAL_PRODUCT_ROOT)}")
        return status
    if not PRODUCT_ROOT.exists():
        status["blocked"] = True
        status["blockers"].append(f"automation product worktree missing: {workspace_relative(PRODUCT_ROOT)}")
        return status

    canonical_branch = git_branch(CANONICAL_PRODUCT_ROOT)
    canonical_dirty = git_status_lines(CANONICAL_PRODUCT_ROOT)
    canonical_head = git_rev("HEAD", cwd=CANONICAL_PRODUCT_ROOT)
    canonical_source_head = git_rev(source_branch, cwd=CANONICAL_PRODUCT_ROOT)
    product_branch = git_branch(PRODUCT_ROOT)
    product_dirty = git_status_lines(PRODUCT_ROOT)
    product_head = git_rev("HEAD", cwd=PRODUCT_ROOT)
    product_source_head = git_rev(source_branch, cwd=PRODUCT_ROOT)
    product_ahead, source_ahead = git_left_right("HEAD", source_branch, cwd=PRODUCT_ROOT)

    status.update(
        {
            "canonical_branch": canonical_branch,
            "canonical_dirty_files": canonical_dirty,
            "canonical_head": canonical_head,
            "canonical_source_head": canonical_source_head,
            "product_branch": product_branch,
            "product_dirty_files": product_dirty,
            "product_head": product_head,
            "product_source_head": product_source_head,
            "product_ahead": product_ahead,
            "source_ahead": source_ahead,
        }
    )
    if canonical_branch != source_branch:
        status["blockers"].append(f"canonical checkout must be on {source_branch}, got {canonical_branch or '(detached)'}")
    if canonical_dirty:
        status["blockers"].append("canonical checkout has uncommitted changes")
    if canonical_head != canonical_source_head:
        status["blockers"].append(f"canonical HEAD does not match {source_branch}")
    if product_branch != PRODUCT_WORKTREE_BRANCH:
        status["blockers"].append(f"automation product worktree must be on {PRODUCT_WORKTREE_BRANCH}, got {product_branch or '(detached)'}")
    if product_dirty:
        status["blockers"].append("automation product worktree has uncommitted changes")
    if canonical_source_head != product_source_head:
        status["blockers"].append(f"{source_branch} resolves differently between canonical checkout and automation worktree")
    if product_ahead:
        status["blockers"].append(f"automation product worktree has {product_ahead} commit(s) not in {source_branch}")

    status["candidate"] = bool(source_ahead > 0)
    status["blocked"] = bool(status["blockers"])
    status["syncable"] = bool(status["candidate"] and not status["blocked"])
    status["up_to_date"] = bool(product_head == canonical_source_head and not status["blocked"])
    status["needs_attention"] = bool(status["candidate"] or status["blocked"])
    return status


def product_sync_action(status: dict[str, Any]) -> str | None:
    """Choose the control-plane action for a product worktree status."""

    if status.get("syncable"):
        return "product_worktree_sync"
    if status.get("blocked") and status.get("needs_attention"):
        return "product_worktree_sync_blocked"
    return None


def product_sync_item(status: dict[str, Any], action: str) -> dict[str, Any]:
    """Create a report/notification item for product worktree sync state."""

    source_head = str(status.get("canonical_source_head") or status.get("product_source_head") or "unknown")
    blocker_digest = compact_digest(json.dumps(status.get("blockers", []), ensure_ascii=False, sort_keys=True))
    suffix = source_head[:12] if action == "product_worktree_sync" else blocker_digest
    state = "pending" if action == "product_worktree_sync" else "blocked"
    title = (
        f"Sync automation product worktree to {status.get('source_branch', 'develop')} {source_head[:12]}"
        if action == "product_worktree_sync"
        else "Automation product worktree sync is blocked"
    )
    return {
        "id": f"{action}-{suffix}",
        "kind": "product_worktree_sync",
        "status": state,
        "display_name": display_name_for_owner("control-plane", title),
        "owner_area": "control-plane",
        "title": title,
        "source_branch": status.get("source_branch", ""),
        "source_head": source_head,
        "product_head": status.get("product_head", ""),
        "source_ahead": status.get("source_ahead", 0),
        "product_ahead": status.get("product_ahead", 0),
        "blockers": status.get("blockers", []),
        "canonical_dirty_files": status.get("canonical_dirty_files", []),
        "product_dirty_files": status.get("product_dirty_files", []),
    }


def record_product_worktree_sync(action: str, status: dict[str, Any], extra: dict[str, Any] | None = None) -> None:
    """Persist the latest product worktree sync status in control-plane state."""

    state = read_json(STATE_PATH) if STATE_PATH.exists() else {}
    if not isinstance(state, dict):
        raise SystemExit("state.json must be a JSON object")
    timestamp = now_iso()
    payload = {
        "action": action,
        "at": timestamp,
        "canonical_head": status.get("canonical_head"),
        "product_head": status.get("product_head"),
        "source_branch": status.get("source_branch"),
        "source_head": status.get("canonical_source_head") or status.get("product_source_head"),
        "source_ahead": status.get("source_ahead"),
        "product_ahead": status.get("product_ahead"),
        "blocked": status.get("blocked", False),
        "blockers": status.get("blockers", []),
    }
    if extra:
        payload.update(extra)
    state["product_worktree_sync"] = payload
    state["last_product_worktree_sync_at"] = timestamp
    state["updated_at"] = timestamp
    write_json(STATE_PATH, state)


def execute_product_worktree_sync(status: dict[str, Any]) -> dict[str, Any]:
    """Fast-forward the automation product worktree to the canonical source branch."""

    if not status.get("syncable"):
        raise SystemExit("product worktree is not syncable")
    before_head = str(status["product_head"])
    source_branch = str(status["source_branch"])
    merge_output = git_text("merge", "--ff-only", source_branch, cwd=PRODUCT_ROOT)
    after = product_worktree_status(source_branch)
    if after.get("blocked") or not after.get("up_to_date"):
        raise SystemExit("product worktree sync did not finish cleanly")
    record_product_worktree_sync(
        "product_worktree_sync",
        after,
        {
            "before_product_head": before_head,
            "after_product_head": after.get("product_head"),
        },
    )
    return {
        "before": status,
        "after": after,
        "before_product_head": before_head,
        "after_product_head": after.get("product_head"),
        "merge_output": merge_output,
    }


def redacted_command_display(argv: list[str], prompt_digest: str) -> str:
    """Format a Codex worker command without storing the full prompt."""

    return f"{command_display(argv)} <tui-paste sha256_16={prompt_digest}>"


def strip_terminal_output(output: str) -> str:
    """Remove terminal controls from captured TUI output."""

    without_ansi = ANSI_RE.sub("", output)
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", without_ansi)


def register_codex_thread_title(session_id: str, display_name: str) -> dict[str, Any]:
    """Make a worker session readable in Codex App thread lists."""

    result: dict[str, Any] = {
        "ok": True,
        "session_id": session_id,
        "display_name": display_name,
        "state_db_updated": False,
        "session_index_appended": False,
    }
    now_ms = int(time.time() * 1000)
    now_seconds = int(now_ms / 1000)
    if CODEX_STATE_DB_PATH.exists():
        try:
            with sqlite3.connect(CODEX_STATE_DB_PATH, timeout=5) as connection:
                cursor = connection.execute(
                    """
                    update threads
                    set title = ?,
                        preview = case when preview = '' then ? else preview end,
                        updated_at = ?,
                        updated_at_ms = ?
                    where id = ?
                    """,
                    (display_name, display_name, now_seconds, now_ms, session_id),
                )
                result["state_db_updated"] = cursor.rowcount > 0
        except sqlite3.Error as exc:
            result["ok"] = False
            result["state_db_error"] = str(exc)
    else:
        result["state_db_missing"] = str(CODEX_STATE_DB_PATH)

    try:
        CODEX_SESSION_INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
        with CODEX_SESSION_INDEX_PATH.open("a", encoding="utf-8") as index_file:
            index_file.write(
                json.dumps(
                    {
                        "id": session_id,
                        "thread_name": display_name,
                        "updated_at": dt.datetime.now(dt.UTC).isoformat().replace("+00:00", "Z"),
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
                + "\n"
            )
        result["session_index_appended"] = True
    except OSError as exc:
        result["ok"] = False
        result["session_index_error"] = str(exc)
    return result


def codex_cd_arg() -> str:
    """Return the workspace-relative Codex automation root."""

    return str(AUTOMATION_ROOT.relative_to(WORKSPACE_ROOT))


def build_worker_prompt(user_prompt: str, done_token: str, *, display_name: str, allow_staging_release: bool = False) -> str:
    """Wrap a worker prompt with control-plane boundaries and completion sentinel."""

    if not done_token.startswith(WORKER_DONE_PREFIX):
        raise SystemExit("worker done token must use the configured prefix")
    done_suffix = done_token.removeprefix(WORKER_DONE_PREFIX)
    if allow_staging_release:
        escalation_boundary = (
            "- Stop and ask before touching auth, security, payments, billing, provider state, DB schema, migrations, secrets, "
            "dependency updates, destructive cleanup, broad refactors, cross-service behavior, ambiguous product/UX specifications, "
            "production deploy, or any deploy outside the staging release workorder."
        )
        operation_boundary = (
            "- Release worker exception: staging deploy is allowed only when the release workorder gates pass, "
            "and only through the explicit workspace-deploy runner command in the task. Do not run production release apply, "
            "Docker, migrations, destroy, Auth0 changes, secret changes, WAF blocking, provider destructive actions, manual stage, push, "
            "or arbitrary deploy commands."
        )
    else:
        escalation_boundary = "- Stop and ask before touching auth, security, payments, billing, deploy, provider state, DB schema, migrations, secrets, dependency updates, destructive cleanup, broad refactors, cross-service behavior, or ambiguous product/UX specifications."
        operation_boundary = "- Do not deploy, run Docker, run migrations, destroy resources, change Auth0, change secrets, mutate provider state, stage, commit, or push."
    return "\n".join(
        [
            f"Thread title: {display_name}",
            "",
            "You are a route2048 automation worker controlled by the automation control plane.",
            "",
            "Boundaries:",
            "- Keep control-plane state and reports under codex-automation/apps/route2048.",
            "- Keep product investigation and edits under codex-automation/.worktrees/route2048.",
            "- Do not edit apps/route2048 unless the workorder is an explicit promotion or merge task.",
            escalation_boundary,
            operation_boundary,
            "",
            "Task:",
            user_prompt.strip(),
            "",
            "When this turn is complete, end your final answer with one completion line.",
            f"The line must be the literal prefix `{WORKER_DONE_PREFIX}` followed immediately by the suffix `{done_suffix}`.",
            "Do not add quotes, spaces, or other text on that completion line.",
        ]
    )


def build_codex_argv(
    *,
    resume_session_id: str | None,
    sandbox: str,
    approval_policy: str,
) -> list[str]:
    """Build an interactive Codex CLI command, not `codex exec`."""

    base = [
        "codex",
        "-C",
        codex_cd_arg(),
        "-s",
        sandbox,
        "-a",
        approval_policy,
        "--no-alt-screen",
    ]
    if resume_session_id:
        return [*base, "resume", resume_session_id]
    return base


def run_interactive_codex(
    argv: list[str],
    *,
    prompt: str,
    done_token: str,
    resume_session_id: str | None,
    timeout_seconds: int,
) -> dict[str, Any]:
    """Open interactive Codex, paste a prompt like a manual TUI user, then close after the sentinel."""

    expect_path = shutil.which("expect")
    if not expect_path:
        raise SystemExit("worker-dispatch requires the `expect` command")
    started_at = time.monotonic()
    script = r"""
set run_timeout [lindex $argv 0]
set done_token [lindex $argv 1]
set prompt_path [lindex $argv 2]
set cmd [lrange $argv 3 end]
set prompt_file [open $prompt_path r]
set prompt [read $prompt_file]
close $prompt_file
set transcript ""
set startup_timeout 20
set idle_timeout 120
set prompt_sent 0
set exit_sent 0
set timeout $startup_timeout
set stty_init "rows 24 columns 80"

proc submit_prompt_once {} {
    global prompt prompt_sent idle_timeout timeout
    if {$prompt_sent == 0} {
        send -- "\033\[200~"
        send -- $prompt
        send -- "\033\[201~"
        after 100
        send -- "\r"
        set prompt_sent 1
        set timeout $idle_timeout
    }
}

spawn {*}$cmd
expect {
    -exact "\033\[6n" {
        send "\033\[1;1R"
        exp_continue
    }
    -exact "\033\[c" {
        send "\033\[?64;1;2;6;9;15;18;21;22c"
        exp_continue
    }
    -exact "\033\[?u" {
        send "\033\[?0u"
        exp_continue
    }
    -exact "\033\]10;?\033\\" {
        send "\033\]10;rgb:ffff/ffff/ffff\033\\"
        exp_continue
    }
    -exact "\033\]11;?\033\\" {
        send "\033\]11;rgb:0000/0000/0000\033\\"
        exp_continue
    }
    eof {
        catch wait result
        exit [lindex $result 3]
    }
    timeout {
        if {$prompt_sent == 0} {
            submit_prompt_once
            exp_continue
        }
        if {$exit_sent == 0} {
            send -- "/exit\n"
            after 200
            send -- "\r"
            set exit_sent 1
            set timeout 30
            exp_continue
        }
        puts stderr "timeout waiting for Codex TUI to exit"
        exit 124
    }
    -re ".+" {
        append transcript $expect_out(0,string)
        if {[string length $transcript] > 20000} {
            set transcript [string range $transcript end-20000 end]
        }
        if {$prompt_sent == 0} {
            after 1000
            submit_prompt_once
        }
        if {$exit_sent == 0 && [string first $done_token $transcript] >= 0} {
            send -- "/exit\n"
            after 200
            send -- "\r"
            set exit_sent 1
            set timeout 30
        }
        exp_continue
    }
}
"""
    env = os.environ.copy()
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    env["COLUMNS"] = "80"
    env["LINES"] = "24"
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".expect", delete=False) as script_file:
            script_file.write(script)
            script_path = script_file.name
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".prompt", delete=False) as prompt_file:
            prompt_file.write(prompt)
            prompt_path = prompt_file.name
        try:
            completed = subprocess.run(
                [expect_path, script_path, str(timeout_seconds), done_token, prompt_path, *argv],
                cwd=WORKSPACE_ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=timeout_seconds + 30,
                check=False,
            )
        finally:
            Path(script_path).unlink(missing_ok=True)
            Path(prompt_path).unlink(missing_ok=True)
    except subprocess.TimeoutExpired as exc:
        output = "".join(part for part in (exc.stdout or "", exc.stderr or ""))
        raise SystemExit(f"interactive Codex worker subprocess timed out; tail={output[-1200:]}") from exc

    output = completed.stdout + completed.stderr
    session_id = resume_session_id
    match = WORKER_SESSION_RE.search(output)
    if match:
        session_id = match.group(1)
    clean_output = strip_terminal_output(output)
    compact_output = re.sub(r"\s+", "", clean_output)
    if done_token not in clean_output and done_token not in compact_output:
        raise SystemExit(f"interactive Codex worker exited before emitting the completion sentinel; tail={output[-1200:]}")
    if completed.returncode != 0:
        raise SystemExit(f"interactive Codex worker exited with status {completed.returncode}; tail={output[-1200:]}")
    if not session_id:
        raise SystemExit("could not determine Codex worker session id")
    return {
        "exit_code": completed.returncode,
        "session_id": session_id,
        "duration_seconds": round(time.monotonic() - started_at, 3),
        "done_token": done_token,
        "output_bytes": len(output.encode("utf-8", errors="replace")),
    }


def clean_metadata_value(value: str) -> str:
    """Normalize a Markdown metadata value."""

    return value.strip().strip("`").strip()


def split_metadata_values(value: str) -> list[str]:
    """Split comma-separated Markdown metadata into lowercase values."""

    return [
        clean_metadata_value(part).lower()
        for part in value.replace("`", "").split(",")
        if clean_metadata_value(part)
    ]


def parse_finding(path: Path, legacy_status: str) -> dict[str, Any]:
    """Extract compact metadata from a legacy finding Markdown file."""

    metadata = {
        "title": "",
        "category": "",
        "priority": "",
        "severity": "",
        "confidence": "",
        "effort": "",
        "owner_area": "",
        "status": "",
    }
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# Finding:"):
            metadata["title"] = line.removeprefix("# Finding:").strip()
        elif line.startswith("- Category:"):
            metadata["category"] = line.removeprefix("- Category:").strip()
        elif line.startswith("- Priority:"):
            metadata["priority"] = line.removeprefix("- Priority:").strip()
        elif line.startswith("- Severity:"):
            metadata["severity"] = line.removeprefix("- Severity:").strip()
        elif line.startswith("- Confidence:"):
            metadata["confidence"] = line.removeprefix("- Confidence:").strip()
        elif line.startswith("- Effort:"):
            metadata["effort"] = line.removeprefix("- Effort:").strip()
        elif line.startswith("- Owner area:"):
            metadata["owner_area"] = line.removeprefix("- Owner area:").strip()
        elif line.startswith("- Status:"):
            metadata["status"] = line.removeprefix("- Status:").strip()

    relative_path = path.relative_to(WORKSPACE_ROOT)
    missing_fields = [
        field
        for field in ("title", "category", "priority", "severity", "effort", "owner_area")
        if not clean_metadata_value(metadata[field])
    ]
    if missing_fields:
        raise SystemExit(f"{relative_path} missing required finding metadata: {', '.join(missing_fields)}")

    stem = path.stem
    return {
        "legacy_status": legacy_status,
        "source_path": str(relative_path),
        "filename": path.name,
        "stem": stem,
        "title": metadata["title"],
        "category": metadata["category"],
        "categories": split_metadata_values(metadata["category"]),
        "priority": clean_metadata_value(metadata["priority"]),
        "severity": clean_metadata_value(metadata["severity"]).lower(),
        "confidence": clean_metadata_value(metadata["confidence"]).lower(),
        "effort": clean_metadata_value(metadata["effort"]).lower(),
        "owner_area": metadata["owner_area"],
        "owner_areas": split_metadata_values(metadata["owner_area"]),
        "inline_status": clean_metadata_value(metadata["status"]).lower(),
    }


def read_legacy_findings() -> list[dict[str, Any]]:
    """Read legacy finding metadata without mutating legacy files."""

    findings: list[dict[str, Any]] = []
    for legacy_status in LEGACY_STATUS_ORDER:
        status_dir = LEGACY_FINDINGS_ROOT / legacy_status
        if not status_dir.exists():
            continue
        for path in sorted(status_dir.glob("*.md")):
            findings.append(parse_finding(path, legacy_status))
    return findings


def is_cross_service_owner(owner_areas: list[str]) -> bool:
    """Return whether owner metadata spans multiple service-like areas."""

    service_areas = {area for area in owner_areas if area in SERVICE_OWNER_AREAS}
    return len(service_areas) > 1


def requires_approval(finding: dict[str, Any]) -> bool:
    """Classify findings that must stay approval-gated."""

    categories = set(finding["categories"])
    owner_areas = set(finding["owner_areas"])
    if finding["priority"].upper() == "P1":
        return True
    if finding["severity"] == "high":
        return True
    if "security_or_secret" in categories:
        return True
    if owner_areas & APPROVAL_OWNER_TERMS:
        return True
    if is_cross_service_owner(finding["owner_areas"]):
        return True
    if "refactor" in categories:
        return True

    searchable = " ".join(
        [
            finding["title"],
            finding["filename"],
            " ".join(finding["categories"]),
            " ".join(finding["owner_areas"]),
        ]
    ).lower()
    return any(term in searchable for term in APPROVAL_TEXT_TERMS)


def import_bucket_for(finding: dict[str, Any]) -> str:
    """Choose the dry-run import bucket for one legacy finding."""

    if finding["legacy_status"] == "done":
        return "legacy_done_superseded"
    if finding["legacy_status"] != "open":
        return f"legacy_{finding['legacy_status']}"
    if requires_approval(finding):
        return "approval_needed"
    if finding["effort"] == "low":
        return "worker_revalidate_low"
    if finding["effort"] == "medium":
        return "worker_revalidate_medium"
    return "worker_revalidate_other"


def proposal_status(bucket: str) -> str:
    """Map an import bucket to a queue proposal status."""

    if bucket == "approval_needed":
        return "blocked"
    if bucket == "legacy_done_superseded":
        return "superseded"
    return "pending"


def normalized_owner_area(value: str) -> str:
    """Choose the first owner-area token for worker routing."""

    owner_areas = split_metadata_values(value)
    if not owner_areas:
        raise SystemExit("queue item owner_area must not be empty")
    return owner_areas[0]


def build_legacy_import_proposals(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build deterministic queue-entry proposals from legacy findings."""

    proposals: list[dict[str, Any]] = []
    for finding in findings:
        bucket = import_bucket_for(finding)
        proposals.append(
            {
                "id": f"legacy-import-{bucket}-{finding['stem']}",
                "kind": "legacy_finding_import",
                "status": proposal_status(bucket),
                "bucket": bucket,
                "legacy_status": finding["legacy_status"],
                "source_path": finding["source_path"],
                "owner_area": finding["owner_area"],
                "priority": finding["priority"],
                "severity": finding["severity"],
                "effort": finding["effort"],
                "title": finding["title"],
                "summary": f"Import legacy finding `{finding['filename']}` as `{bucket}`.",
            }
        )
    return proposals


def count_by_key(items: list[dict[str, Any]], key: str, ordered_keys: tuple[str, ...]) -> dict[str, int]:
    """Count dictionaries by a key while preserving a stable order."""

    counts = {item_key: 0 for item_key in ordered_keys}
    for item in items:
        item_key = str(item.get(key, ""))
        counts[item_key] = counts.get(item_key, 0) + 1
    return counts


def legacy_import_dry_run(compact: bool = False) -> dict[str, Any]:
    """Produce legacy finding import proposals without writing queue state."""

    findings = read_legacy_findings()
    proposals = build_legacy_import_proposals(findings)
    bucket_keys = tuple(dict.fromkeys((*IMPORT_BUCKET_ORDER, *(proposal["bucket"] for proposal in proposals))))
    payload: dict[str, Any] = {
        "ok": True,
        "mutated": False,
        "legacy_findings_root": str(LEGACY_FINDINGS_ROOT.relative_to(WORKSPACE_ROOT)),
        "legacy_status_counts": count_by_key(findings, "legacy_status", LEGACY_STATUS_ORDER),
        "import_bucket_counts": count_by_key(proposals, "bucket", bucket_keys),
        "proposal_count": len(proposals),
    }
    if compact:
        payload["proposals_omitted"] = True
        payload["proposals_hint"] = "rerun legacy-import --dry-run --json without --compact to emit proposals"
        return payload
    payload["proposals"] = proposals
    return payload


def next_dispatchable_proposal(queue: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Select the next safe legacy finding proposal that is not already queued."""

    queued_ids = {str(item.get("id")) for item in queue}
    proposals = build_legacy_import_proposals(read_legacy_findings())
    dispatchable = [
        proposal
        for proposal in proposals
        if proposal["bucket"] in DISPATCHABLE_BUCKETS and proposal["status"] == "pending" and proposal["id"] not in queued_ids
    ]
    dispatchable.sort(key=lambda proposal: (DISPATCHABLE_BUCKETS.index(proposal["bucket"]), proposal["id"]))
    return dispatchable[0] if dispatchable else None


def queue_item_from_proposal(proposal: dict[str, Any]) -> dict[str, Any]:
    """Create a control-plane queue item from a legacy import proposal."""

    timestamp = now_iso()
    item = dict(proposal)
    item.update(
        {
            "attempts": 0,
            "created_at": timestamp,
            "dispatch_owner_area": normalized_owner_area(proposal["owner_area"]),
            "display_name": display_name_for_item(proposal),
            "status": "pending",
            "updated_at": timestamp,
        }
    )
    return item


def pending_queue_item(queue: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the oldest pending legacy finding queue item."""

    for item in queue:
        if item.get("kind") == "legacy_finding_import" and item.get("status") == "pending":
            return item
    return None


def pending_release_queue_item(queue: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the oldest pending release queue item."""

    for item in queue:
        if item.get("kind") == "staging_release" and item.get("status") == "pending":
            return item
    return None


def release_queue_item_exists(queue: list[dict[str, Any]], release_id: str) -> bool:
    """Return whether a release queue item already exists for a release id."""

    return any(item.get("id") == release_id for item in queue)


def queue_item_has_result_file(item: dict[str, Any]) -> bool:
    """Return whether a queue item already has a worker result file."""

    workorder_id = str(item.get("id") or "")
    if not workorder_id:
        return False
    return result_path_for_workorder_id(workorder_id).exists()


def dispatched_without_result_item(queue: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the oldest dispatched queue item that still needs a result JSON."""

    for item in queue:
        if item.get("status") not in {"dispatched", "result_requested"}:
            continue
        if item.get("result_digest") or item.get("result_status"):
            continue
        if queue_item_has_result_file(item):
            continue
        return item
    return None


def release_config(env: str) -> dict[str, str]:
    """Return release-lane configuration for an environment."""

    if env not in RELEASE_ENV_CONFIG:
        allowed = ", ".join(sorted(RELEASE_ENV_CONFIG))
        raise SystemExit(f"unsupported deploy environment `{env}`; expected one of: {allowed}")
    return RELEASE_ENV_CONFIG[env]


def release_status(env: str = "staging") -> dict[str, Any]:
    """Evaluate whether a deploy release lane can run."""

    config = release_config(env)
    source_branch = config["source_branch"]
    target_branch = config["target_branch"]
    status: dict[str, Any] = {
        "ok": True,
        "env": env,
        "source_branch": source_branch,
        "target_branch": target_branch,
        "release_ref": config["release_ref"],
        "candidate": False,
        "blocked": False,
        "blockers": [],
        "dirty_files": [],
    }
    if not DEPLOYCTL_PATH.exists():
        status["blocked"] = True
        status["blockers"].append(f"deployctl missing: {workspace_relative(DEPLOYCTL_PATH)}")
    if not WORKSPACE_DEPLOYCTL_RUNNER.exists():
        status["blocked"] = True
        status["blockers"].append(f"workspace deployctl runner missing: {WORKSPACE_DEPLOYCTL_RUNNER}")
    if not CANONICAL_PRODUCT_ROOT.exists():
        status["blocked"] = True
        status["blockers"].append(f"canonical product root missing: {workspace_relative(CANONICAL_PRODUCT_ROOT)}")
        return status

    current_branch = git_branch(CANONICAL_PRODUCT_ROOT)
    dirty_files = git_status_lines(CANONICAL_PRODUCT_ROOT)
    source_head = git_rev(source_branch)
    target_head = git_rev(target_branch)
    source_ahead, target_ahead = git_left_right(source_branch, target_branch)
    status.update(
        {
            "current_branch": current_branch,
            "dirty_files": dirty_files,
            "source_ahead": source_ahead,
            "source_head": source_head,
            "target_ahead": target_ahead,
            "target_head": target_head,
        }
    )
    if env == "prod":
        status["blocked"] = True
        status["blockers"].append("prod release apply requires explicit human approval")
    if current_branch != source_branch:
        status["blocked"] = True
        status["blockers"].append(f"canonical checkout must stay on {source_branch}, got {current_branch or '(detached)'}")
    if dirty_files:
        status["blocked"] = True
        status["blockers"].append("canonical checkout has uncommitted changes")
    if target_ahead:
        status["blocked"] = True
        status["blockers"].append(f"{target_branch} has {target_ahead} commit(s) not in {source_branch}")
    status["candidate"] = bool(source_ahead > 0)
    status["deployable"] = bool(status["candidate"] and not status["blocked"])
    return status


def release_id_for_status(status: dict[str, Any]) -> str:
    """Return a stable release workorder id for a release status."""

    env = str(status["env"])
    source_head = str(status.get("source_head") or "unknown")
    return f"release-{env}-{source_head[:12]}"


def queue_item_from_release_status(status: dict[str, Any]) -> dict[str, Any]:
    """Create a release queue item from release status."""

    timestamp = now_iso()
    env = str(status["env"])
    source_branch = str(status["source_branch"])
    target_branch = str(status["target_branch"])
    source_head = str(status["source_head"])
    item_id = release_id_for_status(status)
    title = f"Deploy {env} from {source_branch} {source_head[:12]}"
    return {
        "attempts": 0,
        "created_at": timestamp,
        "current_branch": status.get("current_branch", ""),
        "dirty_files": status.get("dirty_files", []),
        "dispatch_owner_area": RELEASE_OWNER_AREA,
        "display_name": display_name_for_owner(RELEASE_OWNER_AREA, title),
        "env": env,
        "id": item_id,
        "kind": "staging_release",
        "owner_area": RELEASE_OWNER_AREA,
        "release_ref": status["release_ref"],
        "source_ahead": status["source_ahead"],
        "source_branch": source_branch,
        "source_head": source_head,
        "status": "pending",
        "target_ahead": status["target_ahead"],
        "target_branch": target_branch,
        "target_head": status["target_head"],
        "title": title,
        "updated_at": timestamp,
    }


def next_release_candidate(queue: list[dict[str, Any]], *, env: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Return release status and a queue item when a new release is needed."""

    status = release_status(env)
    if not status.get("candidate"):
        return status, None
    release_id = release_id_for_status(status)
    if release_queue_item_exists(queue, release_id):
        return status, None
    if status.get("blocked"):
        return status, None
    return status, queue_item_from_release_status(status)


def workorder_path_for(item: dict[str, Any]) -> Path:
    """Return the deterministic workorder path for a queue item."""

    return WORKORDERS_ROOT / f"{item['id']}.json"


def result_path_for_workorder_id(workorder_id: str) -> Path:
    """Return the deterministic worker result path for a workorder."""

    return WORKORDERS_ROOT / f"{workorder_id}.result.json"


def build_release_workorder(item: dict[str, Any]) -> dict[str, Any]:
    """Build a workorder for a staging release worker."""

    env = str(item["env"])
    config = release_config(env)
    result_path = result_path_for_workorder_id(item["id"])
    return {
        "created_at": now_iso(),
        "id": item["id"],
        "kind": "staging_release",
        "display_name": item.get("display_name") or display_name_for_item(item),
        "env": env,
        "owner_area": RELEASE_OWNER_AREA,
        "queue_item": item,
        "release": {
            "api_url": config["api_url"],
            "base_url": config["base_url"],
            "orchestrator_url": config["orchestrator_url"],
            "payments_api_url": config["payments_api_url"],
            "release_ref": config["release_ref"],
            "source_branch": config["source_branch"],
            "source_head": item["source_head"],
            "target_branch": config["target_branch"],
            "target_head_before": item["target_head"],
        },
        "runtime": {
            "worker_project_root": workspace_relative(AUTOMATION_ROOT),
            "deploy_workspace_root": str(WORKSPACE_ROOT),
            "deploy_runner": str(WORKSPACE_DEPLOYCTL_RUNNER),
            "deploy_app": "route2048",
            "deploy_env": env,
            "isolated_release_apply": True,
        },
        "result_path": workspace_relative(result_path),
        "result_schema": {
            "changed_files": "array of workspace-relative paths; use [] unless reports were written",
            "needs_user": "boolean",
            "next_action": "monitor | ask_user | retry_deploy | no_action",
            "recommendation": "deployed | retry_deploy | ask_user | approval_required | no_action",
            "risk": "low | medium | high | unknown",
            "session_id": "Codex worker session id if known; empty string allowed",
            "status": "staging_deployed | staging_deploy_blocked | failed",
            "summary": "short deploy result summary",
            "verification": {
                "already_run": "array of strings or compact JSON command evidence objects",
                "suggested_commands": "array of strings or compact JSON command objects",
            },
            "workorder_id": item["id"],
        },
        "safety": {
            "allow_branch_promotion": True,
            "allow_staging_release_apply": env == "staging",
            "allow_prod_release_apply": False,
            "canonical_product_root": workspace_relative(CANONICAL_PRODUCT_ROOT),
            "forbidden": [
                "production release apply without explicit human approval",
                "Docker service startup, DB migrations, destroy, Auth0 changes, secret changes, WAF blocking, provider destructive actions, manual stage, push",
            ],
            "release_source": "deploy staging only from refs/heads/staging after fast-forwarding staging from develop",
            "release_runner": f"workspace-deploy deployctl_runner.py with --workspace {WORKSPACE_ROOT}",
            "result_write_path": workspace_relative(result_path),
        },
    }


def build_workorder(item: dict[str, Any]) -> dict[str, Any]:
    """Build a workorder for a focused worker investigation."""

    if item.get("kind") == "staging_release":
        return build_release_workorder(item)

    result_path = result_path_for_workorder_id(item["id"])
    return {
        "created_at": now_iso(),
        "id": item["id"],
        "kind": "legacy_finding_revalidation",
        "display_name": item.get("display_name") or display_name_for_item(item),
        "owner_area": item["dispatch_owner_area"],
        "queue_item": item,
        "result_path": workspace_relative(result_path),
        "result_schema": {
            "changed_files": "array of workspace-relative paths; empty for read-only investigation",
            "needs_user": "boolean",
            "next_action": "fix_with_worker | ask_user | close_candidate | requeue_investigation | no_action",
            "recommendation": "fix_with_worker | safe_fix_candidate | ask_user | close_candidate | more_investigation | approval_required | no_action",
            "risk": "low | medium | high | unknown",
            "session_id": "Codex worker session id if known; empty string allowed",
            "status": "still_valid | stale_or_invalid | safe_fix_candidate | approval_required | needs_more_investigation | failed",
            "summary": "short Japanese or English summary",
            "verification": {
                "already_run": "array of strings or compact JSON evidence objects",
                "suggested_commands": "array of strings or compact JSON command objects",
            },
            "workorder_id": item["id"],
        },
        "safety": {
            "allow_control_plane_result_write": True,
            "allow_product_edits": False,
            "allowed_root": "codex-automation/.worktrees/route2048",
            "result_write_path": workspace_relative(result_path),
            "forbidden": [
                "auth/security/payments/billing/deploy/provider/DB/secret/dependency/destructive/broad-refactor/spec changes",
                "Docker, migrations, deploy, provider state, stage, commit, push",
            ],
        },
    }


def release_worker_prompt_for_workorder(item: dict[str, Any], workorder_path: Path) -> str:
    """Build a staging deploy worker prompt."""

    env = str(item["env"])
    config = release_config(env)
    result_path = result_path_for_workorder_id(item["id"])
    branch_promote_command = command_display(
        ["git", "-C", str(CANONICAL_PRODUCT_ROOT), "branch", "-f", config["target_branch"], config["source_branch"]]
    )
    return "\n".join(
        [
            f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
            "",
            "Run one route2048 control-plane release workorder.",
            "",
            f"Worker project root: {workspace_relative(AUTOMATION_ROOT)}",
            f"Deploy workspace root: {WORKSPACE_ROOT}",
            f"Deploy runner: {WORKSPACE_DEPLOYCTL_RUNNER}",
            f"Workorder: {workspace_relative(workorder_path)}",
            f"Result file: {workspace_relative(result_path)}",
            f"Environment: {env}",
            f"Source branch: {config['source_branch']}",
            f"Target branch / release ref: {config['target_branch']}",
            f"Expected source head: {item['source_head']}",
            "",
            "Hard gates:",
            "- This workorder permits staging release only. Do not run production release apply.",
            "- This thread must stay in the Codex App codex-automation project, but every deploy command must explicitly target `/Users/takatoshi/workspace` through deployctl_runner.py.",
            "- Do not run Docker service startup, DB migrations, destroy, Auth0 changes, secret changes, WAF blocking, provider destructive actions, manual git stage, push, or modify files outside the release/report result boundary.",
            "- Do not use repo-relative deployctl commands from codex-automation.",
            "- Before mutating anything, verify canonical checkout `/Users/takatoshi/workspace/apps/route2048` is on `develop`, clean, and `develop...staging` has develop ahead and staging not ahead.",
            "- If any gate fails, do not deploy. Write a result JSON with status `staging_deploy_blocked`, needs_user true, and next_action `ask_user`.",
            "",
            "Staging release procedure:",
            f"1. Run `{branch_promote_command}` to fast-forward the staging ref without switching the editor checkout away from develop.",
            f"2. Run `{deploy_runner_command(env, 'validate')}`.",
            f"3. Run `{deploy_runner_command(env, 'state', 'doctor')}`.",
            f"4. Run `{deploy_runner_command(env, 'release', 'plan', '--ref', config['release_ref'])}`.",
            f"5. Run `{deploy_runner_command(env, 'release', 'apply', '--ref', config['release_ref'], '--isolated', '--yes')}`.",
            f"6. Run `{deploy_runner_command(env, 'test', 'smoke', '--base-url', config['base_url'])}`.",
            f"7. Run `{deploy_runner_command(env, 'test', 'live-smoke', '--base-url', config['base_url'], '--api-url', config['api_url'], '--payments-api-url', config['payments_api_url'], '--orchestrator-url', config['orchestrator_url'])}`.",
            "8. Write exactly one result JSON at the Result file path. Include command evidence, changed_files, risk, and residual risk.",
            "",
            "The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, changed_files, verification, needs_user, risk, next_action.",
            "Use status `staging_deployed`, recommendation `deployed`, needs_user false, next_action `monitor` only after the release and smoke checks pass.",
            "End with a concise Japanese status and the result file path.",
        ]
    )


def worker_prompt_for_workorder(item: dict[str, Any], workorder_path: Path) -> str:
    """Build a product-read-only worker prompt for a queued workorder."""

    if item.get("kind") == "staging_release":
        return release_worker_prompt_for_workorder(item, workorder_path)

    return "\n".join(
        [
            f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
            "",
            "Run one route2048 control-plane workorder as a product-read-only investigation.",
            "",
            f"Workorder: {workspace_relative(workorder_path)}",
            f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
            f"Finding: {item['source_path']}",
            f"Title: {item['title']}",
            f"Owner area: {item['dispatch_owner_area']}",
            "",
            "Instructions:",
            "- Read the workorder JSON and the finding file.",
            "- Read only the source or test files needed to decide whether the finding is still valid.",
            "- Do not edit product/source files, stage, commit, push, deploy, run Docker, run migrations, touch secrets, or mutate provider state.",
            "- Write exactly one result JSON file at the Result file path. That control-plane result file is the only allowed write.",
            "- If the finding looks approval-gated or ambiguous, stop and say what approval or decision is needed.",
            "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, changed_files, verification, needs_user, risk, next_action.",
            "- End with a concise Japanese status: still valid or stale, likely fix boundary, focused verification command, recommended next status, and the result file path.",
        ]
    )


def release_result_request_prompt(item: dict[str, Any], workorder_path: Path) -> str:
    """Build a prompt asking a release worker to write a missing result."""

    return "\n".join(
        [
            f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
            "",
            "Continue this route2048 release workorder only far enough to write the missing result JSON.",
            "",
            f"Workorder: {workspace_relative(workorder_path)}",
            f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
            f"Environment: {item.get('env', 'staging')}",
            f"Source branch: {item.get('source_branch', 'develop')}",
            f"Target branch / release ref: {item.get('target_branch', 'staging')}",
            "",
            "Instructions:",
            "- Reuse prior context from this same release worker thread.",
            "- Do not retry deploy work unless the missing result requires only reading command evidence already produced.",
            "- Do not run production release apply, Docker service startup, migrations, destroy, Auth0 changes, secret changes, WAF blocking, push, or provider destructive actions.",
            "- Write exactly one result JSON at the Result file path.",
            "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, changed_files, verification, needs_user, risk, next_action.",
            "- End with a concise Japanese status and the result file path.",
        ]
    )


def worker_result_request_prompt(item: dict[str, Any], workorder_path: Path) -> str:
    """Build a prompt asking an existing worker to write its missing result."""

    if item.get("kind") == "staging_release":
        return release_result_request_prompt(item, workorder_path)

    return "\n".join(
        [
            f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
            "",
            "Continue this route2048 control-plane workorder only far enough to write the missing result JSON.",
            "",
            f"Workorder: {workspace_relative(workorder_path)}",
            f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
            f"Finding: {item['source_path']}",
            f"Title: {item['title']}",
            f"Owner area: {item['dispatch_owner_area']}",
            "",
            "Instructions:",
            "- Read the workorder JSON and the finding file.",
            "- Reuse any prior investigation context in this same worker thread when available.",
            "- Read only the source or test files needed to decide whether the finding is still valid.",
            "- Do not edit product/source files, stage, commit, push, deploy, run Docker, run migrations, touch secrets, or mutate provider state.",
            "- Your only allowed write is exactly one result JSON file at the Result file path.",
            "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, changed_files, verification, needs_user, risk, next_action.",
            "- End with a concise Japanese status and the result file path.",
        ]
    )


def report_path(slug: str) -> Path:
    """Return a dated control-plane report path."""

    normalized_slug = slug.removesuffix(".md")
    return dated_child(REPORTS_ROOT, f"{run_timestamp()}-{normalized_slug}.md")


def write_run_report(action: str, item: dict[str, Any] | None, dispatch_result: dict[str, Any] | None, notes: list[str]) -> Path:
    """Write a concise control-plane run report."""

    path = report_path("control-plane-run.md")
    lines = [
        "# Control Plane Run",
        "",
        f"Date: {now_iso()}",
        f"Action: {action}",
        "",
        "## Item",
        "",
    ]
    if item:
        lines.extend(
            [
                f"- id: {item['id']}",
                f"- display_name: {item.get('display_name') or display_name_for_item(item)}",
                f"- title: {item.get('title', '')}",
                f"- owner_area: {item.get('dispatch_owner_area', item.get('owner_area', ''))}",
                f"- source_path: {item.get('source_path', '')}",
                f"- status: {item.get('status', '')}",
            ]
        )
    else:
        lines.append("- none")
    lines.extend(["", "## Dispatch", ""])
    if dispatch_result:
        lines.extend(
            [
                f"- session_id: {dispatch_result.get('session_id', '')}",
                f"- display_name: {dispatch_result.get('display_name', '')}",
                f"- reused_existing_worker: {dispatch_result.get('reused_existing_worker', False)}",
                f"- workorder_id: {dispatch_result.get('dispatch', {}).get('workorder_id', '')}",
            ]
        )
    else:
        lines.append("- none")
    lines.extend(["", "## Notes", ""])
    lines.extend(f"- {note}" for note in notes)
    write_text(path, "\n".join(lines) + "\n")
    return path


def dispatch_queue_item(item: dict[str, Any], args: argparse.Namespace, *, action: str, notes: list[str]) -> dict[str, Any]:
    """Write a workorder, dispatch it to a worker, update queue state, and notify."""

    queue = read_queue()
    item_index = find_queue_item_index(queue, str(item["id"]))
    workorder_path = workorder_path_for(item)
    workorder = build_workorder(item)
    prompt = worker_prompt_for_workorder(item, workorder_path)
    if args.dry_run:
        return {
            "ok": True,
            "mutated": False,
            "action": action,
            "selected_item": item,
            "workorder_path": workspace_relative(workorder_path),
            "worker_prompt_sha256_16": compact_digest(prompt),
        }
    if item_index is None:
        raise SystemExit(f"queue item not found for dispatch: {item['id']}")

    write_json(workorder_path, workorder)
    timeout_seconds = args.timeout_seconds
    if item.get("kind") == "staging_release":
        timeout_seconds = max(timeout_seconds, 7200)
    dispatch_args = argparse.Namespace(
        allow_staging_release=item.get("kind") == "staging_release",
        approval_policy=args.approval_policy,
        display_name=item.get("display_name") or display_name_for_item(item),
        dry_run=False,
        no_reuse=False,
        owner_area=item["dispatch_owner_area"],
        prompt=prompt,
        sandbox=args.sandbox,
        timeout_seconds=timeout_seconds,
        workorder_id=item["id"],
    )
    try:
        dispatch_result = worker_dispatch(dispatch_args)
    except BaseException:
        queue[item_index]["attempts"] = int(queue[item_index].get("attempts", 0)) + 1
        queue[item_index]["status"] = "failed"
        queue[item_index]["updated_at"] = now_iso()
        queue[item_index]["workorder_path"] = workspace_relative(workorder_path)
        write_queue(queue)
        raise

    updated_item = queue[item_index]
    updated_item["attempts"] = int(updated_item.get("attempts", 0)) + 1
    updated_item["dispatched_at"] = now_iso()
    updated_item["display_name"] = dispatch_result["display_name"]
    updated_item["reused_existing_worker"] = dispatch_result["reused_existing_worker"]
    updated_item["session_id"] = dispatch_result["session_id"]
    updated_item["status"] = "dispatched"
    updated_item["updated_at"] = now_iso()
    updated_item["workorder_path"] = workspace_relative(workorder_path)
    write_queue(queue)
    report = write_run_report(action, updated_item, dispatch_result, notes)
    notification = notify_gmail(
        action=action,
        item=updated_item,
        dispatch_result=dispatch_result,
        report=report,
        send=args.send_gmail,
        force=args.force_notify,
        to_address=args.to,
    )
    return {
        "ok": True,
        "mutated": True,
        "action": action,
        "notification": notification,
        "report_path": workspace_relative(report),
        "selected_item": updated_item,
        "session_id": dispatch_result["session_id"],
        "reused_existing_worker": dispatch_result["reused_existing_worker"],
        "workorder_path": workspace_relative(workorder_path),
    }


def result_digest(result: dict[str, Any]) -> str:
    """Return a stable digest for a worker result payload."""

    return hashlib.sha256(json.dumps(result, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def queue_status_for_result(result: dict[str, Any]) -> str:
    """Map a normalized worker result to the next queue status."""

    if result["needs_user"] or result["recommendation"] in {"approval_required", "ask_user"}:
        return "needs_user"
    return RESULT_STATUS_TO_QUEUE_STATUS[result["status"]]


def resolve_control_path(value: str) -> Path:
    """Resolve a path passed to the control-plane CLI."""

    path = Path(value)
    if path.is_absolute():
        return path
    candidates = [WORKSPACE_ROOT / path, AUTOMATION_ROOT / path, CONTROL_ROOT / path]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return WORKSPACE_ROOT / path


def default_next_action(status: str, recommendation: str) -> str:
    """Choose a next action when a worker result omits it."""

    if status == "safe_fix_candidate" or recommendation in {"fix_with_worker", "safe_fix_candidate"}:
        return "fix_with_worker"
    if status == "approval_required" or recommendation in {"approval_required", "ask_user"}:
        return "ask_user"
    if status == "stale_or_invalid" or recommendation == "close_candidate":
        return "close_candidate"
    if status == "needs_more_investigation" or recommendation == "more_investigation":
        return "requeue_investigation"
    return "no_action"


def string_list(value: Any, *, field: str) -> list[str]:
    """Validate a list of strings."""

    if value is None:
        return []
    if not isinstance(value, list):
        raise SystemExit(f"worker result field `{field}` must be a list")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise SystemExit(f"worker result field `{field}` must contain only strings")
        if item.startswith("/") or item.startswith("file://"):
            raise SystemExit(f"worker result field `{field}` must use workspace-relative paths or commands")
        result.append(item)
    return result


def verify_jsonable_value(value: Any, *, field: str) -> Any:
    """Validate a worker result evidence value without flattening it."""

    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        if value.startswith("/") or value.startswith("file://"):
            raise SystemExit(f"worker result field `{field}` must not contain absolute paths or file:// URIs")
        return value
    if isinstance(value, list):
        return [verify_jsonable_value(item, field=field) for item in value]
    if isinstance(value, dict):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise SystemExit(f"worker result field `{field}` object keys must be strings")
            normalized[key] = verify_jsonable_value(item, field=f"{field}.{key}")
        return normalized
    raise SystemExit(f"worker result field `{field}` must contain JSON values only")


def evidence_list(value: Any, *, field: str) -> list[Any]:
    """Validate a list of worker verification evidence entries."""

    if value is None:
        return []
    if not isinstance(value, list):
        raise SystemExit(f"worker result field `{field}` must be a list")
    return [verify_jsonable_value(item, field=field) for item in value]


def normalize_worker_result(payload: dict[str, Any], *, expected_workorder_id: str | None = None) -> dict[str, Any]:
    """Validate and normalize a worker result JSON payload."""

    if not isinstance(payload, dict):
        raise SystemExit("worker result must be a JSON object")
    workorder_id = str(payload.get("workorder_id") or "").strip()
    if not workorder_id:
        raise SystemExit("worker result field `workorder_id` is required")
    if expected_workorder_id and workorder_id != expected_workorder_id:
        raise SystemExit(f"worker result workorder_id `{workorder_id}` does not match `{expected_workorder_id}`")
    status = str(payload.get("status") or "").strip()
    if status not in RESULT_STATUS_TO_QUEUE_STATUS:
        allowed = ", ".join(sorted(RESULT_STATUS_TO_QUEUE_STATUS))
        raise SystemExit(f"worker result field `status` must be one of: {allowed}")
    recommendation = str(payload.get("recommendation") or "").strip()
    if not recommendation:
        raise SystemExit("worker result field `recommendation` is required")
    if recommendation not in RESULT_RECOMMENDATIONS:
        allowed = ", ".join(sorted(RESULT_RECOMMENDATIONS))
        raise SystemExit(f"worker result field `recommendation` must be one of: {allowed}")
    risk = str(payload.get("risk") or "unknown").strip()
    if risk not in RESULT_RISKS:
        allowed = ", ".join(sorted(RESULT_RISKS))
        raise SystemExit(f"worker result field `risk` must be one of: {allowed}")
    next_action = str(payload.get("next_action") or default_next_action(status, recommendation)).strip()
    if next_action not in RESULT_NEXT_ACTIONS:
        allowed = ", ".join(sorted(RESULT_NEXT_ACTIONS))
        raise SystemExit(f"worker result field `next_action` must be one of: {allowed}")
    verification = payload.get("verification") or {}
    if not isinstance(verification, dict):
        raise SystemExit("worker result field `verification` must be an object")
    normalized = {
        "changed_files": string_list(payload.get("changed_files"), field="changed_files"),
        "needs_user": bool(payload.get("needs_user")),
        "next_action": next_action,
        "recommendation": recommendation,
        "risk": risk,
        "session_id": str(payload.get("session_id") or "").strip(),
        "status": status,
        "summary": str(payload.get("summary") or "").strip(),
        "verification": {
            "already_run": evidence_list(verification.get("already_run"), field="verification.already_run"),
            "suggested_commands": evidence_list(verification.get("suggested_commands"), field="verification.suggested_commands"),
        },
        "workorder_id": workorder_id,
    }
    if not normalized["summary"]:
        raise SystemExit("worker result field `summary` is required")
    return normalized


def result_paths_for_sync(args: argparse.Namespace) -> list[Path]:
    """Resolve result files selected by worker-sync."""

    if args.result_file:
        return [resolve_control_path(args.result_file)]
    if args.workorder_id:
        return [result_path_for_workorder_id(args.workorder_id)]
    return sorted(WORKORDERS_ROOT.glob("*.result.json"))


def find_queue_item_index(queue: list[dict[str, Any]], workorder_id: str) -> int | None:
    """Find a queue item index by workorder id."""

    for index, item in enumerate(queue):
        if item.get("id") == workorder_id:
            return index
    return None


def next_unsynced_result_path(queue: list[dict[str, Any]]) -> Path | None:
    """Return the first worker result path that still needs state sync."""

    for path in sorted(WORKORDERS_ROOT.glob("*.result.json")):
        result = normalize_worker_result(read_json(path))
        item_index = find_queue_item_index(queue, result["workorder_id"])
        if item_index is None:
            return path
        if queue[item_index].get("result_digest") != result_digest(result):
            return path
    return None


def validate_sync_result_path(path: Path, workorder_id: str, *, dry_run: bool) -> None:
    """Require real syncs to use the deterministic workorder result path."""

    if dry_run:
        return
    expected_path = result_path_for_workorder_id(workorder_id).resolve()
    actual_path = path.resolve()
    if actual_path != expected_path:
        raise SystemExit(
            "worker-sync can only mutate state from the deterministic workorder result path: "
            f"expected {workspace_relative(expected_path)}, got {workspace_relative(actual_path)}"
        )


def update_workorder_with_result(workorder_id: str, result: dict[str, Any], result_path: Path, synced_at: str) -> None:
    """Attach result metadata to the workorder JSON when it exists."""

    workorder_path = WORKORDERS_ROOT / f"{workorder_id}.json"
    if not workorder_path.exists():
        return
    workorder = read_json(workorder_path)
    if not isinstance(workorder, dict):
        raise SystemExit(f"workorder is not a JSON object: {workspace_relative(workorder_path)}")
    workorder["result"] = result
    workorder["result_path"] = workspace_relative(result_path)
    workorder["result_synced_at"] = synced_at
    write_json(workorder_path, workorder)


def write_worker_sync_report(synced: list[dict[str, Any]], skipped: list[dict[str, Any]], missing: list[str]) -> Path:
    """Write a report for a worker-sync run."""

    path = report_path("worker-sync.md")
    lines = [
        "# Worker Sync",
        "",
        f"Date: {now_iso()}",
        "",
        "## Synced",
        "",
    ]
    if synced:
        for item in synced:
            lines.extend(
                [
                    f"- workorder_id: {item['workorder_id']}",
                    f"  status: {item['result_status']} -> {item['queue_status']}",
                    f"  display_name: {item.get('display_name', '')}",
                    f"  result_path: {item['result_path']}",
                ]
            )
    else:
        lines.append("- none")
    lines.extend(["", "## Skipped", ""])
    if skipped:
        for item in skipped:
            lines.append(f"- {item.get('workorder_id', '-')}: {item.get('reason', '-')}")
    else:
        lines.append("- none")
    lines.extend(["", "## Missing", ""])
    if missing:
        lines.extend(f"- {path_value}" for path_value in missing)
    else:
        lines.append("- none")
    write_text(path, "\n".join(lines) + "\n")
    return path


def worker_sync(args: argparse.Namespace) -> dict[str, Any]:
    """Sync worker-written result JSON files into queue and workorder state."""

    queue = read_queue()
    paths = result_paths_for_sync(args)
    synced: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    missing: list[str] = []
    for path in paths:
        if not path.exists():
            missing.append(workspace_relative(path))
            continue
        result = normalize_worker_result(read_json(path), expected_workorder_id=args.workorder_id)
        validate_sync_result_path(path, result["workorder_id"], dry_run=args.dry_run)
        digest = result_digest(result)
        item_index = find_queue_item_index(queue, result["workorder_id"])
        if item_index is None:
            skipped.append({"workorder_id": result["workorder_id"], "reason": "queue item not found"})
            continue
        item = queue[item_index]
        if item.get("result_digest") == digest and not args.force_sync:
            skipped.append({"workorder_id": result["workorder_id"], "reason": "same result already synced"})
            continue
        queue_status = queue_status_for_result(result)
        synced_at = now_iso()
        updated_item = dict(item)
        updated_item.update(
            {
                "needs_user": result["needs_user"],
                "next_action": result["next_action"],
                "recommendation": result["recommendation"],
                "result_digest": digest,
                "result_path": workspace_relative(path),
                "result_status": result["status"],
                "result_summary": result["summary"],
                "result_synced_at": synced_at,
                "risk": result["risk"],
                "status": queue_status,
                "updated_at": synced_at,
                "verification": result["verification"],
            }
        )
        if result["session_id"]:
            updated_item["session_id"] = result["session_id"]
        if not args.dry_run:
            queue[item_index] = updated_item
            update_workorder_with_result(result["workorder_id"], result, path, synced_at)
        synced.append(
            {
                "display_name": updated_item.get("display_name") or display_name_for_item(updated_item),
                "needs_user": result["needs_user"],
                "next_action": result["next_action"],
                "queue_status": queue_status,
                "recommendation": result["recommendation"],
                "result_path": workspace_relative(path),
                "result_status": result["status"],
                "result_summary": result["summary"],
                "risk": result["risk"],
                "workorder_id": result["workorder_id"],
            }
        )
    report = None
    if not args.dry_run and synced:
        write_queue(queue)
    if getattr(args, "write_report", True) and not args.dry_run and (synced or skipped or missing):
        report = write_worker_sync_report(synced, skipped, missing)
    return {
        "ok": True,
        "mutated": bool(synced) and not args.dry_run,
        "dry_run": args.dry_run,
        "missing": missing,
        "report_path": workspace_relative(report) if report else None,
        "skipped": skipped,
        "synced": synced,
    }


def load_opsctl() -> Any:
    """Load the route2048 ops Gmail transport helpers."""

    if not OPSCTL_PATH.is_file():
        raise RuntimeError(f"opsctl.py is missing: {workspace_relative(OPSCTL_PATH)}")
    spec = importlib.util.spec_from_file_location("route2048_opsctl_for_control_plane", OPSCTL_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot import opsctl from {workspace_relative(OPSCTL_PATH)}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def configure_gmail_transport_env() -> None:
    """Point Gmail transport at the operator-local config when present."""

    gmail_dirs = [
        PRODUCT_ROOT / "deploy" / "ops" / ".runtime" / "gmail",
        CANONICAL_PRODUCT_ROOT / "deploy" / "ops" / ".runtime" / "gmail",
    ]
    for gmail_dir in gmail_dirs:
        token_path = gmail_dir / "token.json"
        config_path = gmail_dir / "config.json"
        if token_path.is_file() and not os.environ.get("ROUTE2048_OPS_GMAIL_TOKEN_FILE"):
            os.environ["ROUTE2048_OPS_GMAIL_TOKEN_FILE"] = str(token_path)
        if config_path.is_file() and not os.environ.get("ROUTE2048_OPS_GMAIL_CONFIG_FILE"):
            os.environ["ROUTE2048_OPS_GMAIL_CONFIG_FILE"] = str(config_path)


def notification_state() -> dict[str, Any]:
    """Read control-plane notification state."""

    if not NOTIFICATION_STATE_PATH.exists():
        return {"sent": {}}
    state = read_json(NOTIFICATION_STATE_PATH)
    if not isinstance(state, dict):
        return {"sent": {}}
    sent = state.get("sent")
    if not isinstance(sent, dict):
        state["sent"] = {}
    return state


def update_notification_state(fingerprint: str, payload: dict[str, Any]) -> None:
    """Record a delivered notification."""

    state = notification_state()
    state.setdefault("sent", {})[fingerprint] = payload
    write_json(NOTIFICATION_STATE_PATH, state)


def notification_fingerprint(action: str, item: dict[str, Any] | None, report: Path) -> str:
    """Build a dedupe fingerprint for a meaningful control-plane notification."""

    if item:
        parts = [action, item.get("id", ""), item.get("status", ""), item.get("session_id", ""), item.get("display_name", "")]
    else:
        parts = [action, str(approval_needed_count())]
    return hashlib.sha256("\n".join(str(part) for part in parts).encode("utf-8")).hexdigest()


def notification_sent(fingerprint: str) -> bool:
    """Return whether a notification fingerprint was already delivered."""

    entry = notification_state().get("sent", {}).get(fingerprint)
    return isinstance(entry, dict) and bool(entry.get("sent_at"))


def html_body_from_text(text: str, *, subject: str) -> str:
    """Render a compact plain-text notification body as HTML."""

    blocks: list[str] = []
    for block in text.split("\n\n"):
        stripped = block.strip()
        if not stripped:
            continue
        if stripped.startswith("- "):
            items = []
            for line in stripped.splitlines():
                value = line.strip()
                if value.startswith("- "):
                    items.append(f"<li>{html.escape(value[2:].strip(), quote=True)}</li>")
            blocks.append(f"<ul>{''.join(items)}</ul>")
        else:
            escaped = html.escape(stripped, quote=True).replace("\n", "<br>")
            blocks.append(f"<p>{escaped}</p>")
    return (
        '<!doctype html><html><head><meta charset="UTF-8">'
        f"<title>{html.escape(subject, quote=True)}</title></head>"
        '<body style="margin:0;font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;'
        'font-size:15px;line-height:1.65;color:#101828;">'
        f'<div style="display:none;max-height:0;overflow:hidden;">{html.escape(subject, quote=True)}</div>'
        '<div style="word-break:break-word;">'
        f"{''.join(blocks)}</div></body></html>"
    )


def approval_needed_count() -> int:
    """Count current approval-gated legacy finding proposals."""

    proposals = build_legacy_import_proposals(read_legacy_findings())
    return len([proposal for proposal in proposals if proposal["bucket"] == "approval_needed"])


def notification_subject(action: str, item: dict[str, Any] | None, dispatch_result: dict[str, Any] | None) -> str:
    """Return a phone-friendly Gmail subject."""

    if action == "product_worktree_sync" and item:
        return f"[route2048自動化] worktree更新: {str(item.get('source_head', ''))[:12]}"
    if action == "product_worktree_sync_blocked":
        return "[route2048自動化] worktree更新保留: 要確認"
    if action == "worker_sync" and item:
        display_name = item.get("display_name") or item.get("workorder_id") or "worker result"
        if item.get("kind") == "staging_release" or str(item.get("workorder_id", "")).startswith("release-staging-"):
            if item.get("queue_status") == "deployed":
                return f"[route2048自動化] staging deploy完了: {display_name}"
            return f"[route2048自動化] staging deploy結果: {display_name}"
        if item.get("queue_status") == "needs_user":
            return f"[route2048自動化] 判断待ち: {display_name}"
        return f"[route2048自動化] worker結果: {display_name}"
    if action == "release_candidate" and item:
        return f"[route2048自動化] staging deploy候補: {item.get('source_head', '')[:12]}"
    if action == "release_blocked" and item:
        return f"[route2048自動化] staging deploy保留: {item.get('source_head', '')[:12] or '要確認'}"
    if action == "approval_needed":
        return f"[route2048自動化] 判断待ち: {approval_needed_count()}件 / 安全作業は分離中"
    if action == "failed":
        return "[route2048自動化] 失敗: run-once / 要確認"
    if item and dispatch_result:
        display_name = item.get("display_name") or display_name_for_item(item)
        if dispatch_result.get("reused_existing_worker"):
            return f"[route2048自動化] worker継続: {display_name}"
        return f"[route2048自動化] worker起動: {display_name}"
    return "[route2048自動化] 待機中: 自動対象なし"


def notification_body(action: str, item: dict[str, Any] | None, dispatch_result: dict[str, Any] | None, report: Path) -> str:
    """Return the Japanese notification body."""

    if action == "product_worktree_sync" and item:
        return "\n\n".join(
            [
                "route2048 自動化の product worktree を canonical develop に同期しました。",
                "\n".join(
                    [
                        f"before: {str(item.get('product_head', '-'))[:12]}",
                        f"after: {str(item.get('source_head', '-'))[:12]}",
                        f"source_ahead: {item.get('source_ahead', '-')}",
                    ]
                ),
                "次回以降の heartbeat は、最新の finding と product source を見て worker/release 判定します。",
                f"Report: {workspace_relative(report)}",
            ]
        )
    if action == "product_worktree_sync_blocked" and item:
        blockers = item.get("blockers") or []
        blocker_lines = "\n".join(f"- {blocker}" for blocker in blockers) or "- blocker details missing"
        dirty_files = list(item.get("canonical_dirty_files") or [])[:8]
        dirty_lines = "\n".join(f"- {path}" for path in dirty_files)
        sections = [
            "route2048 自動化は product worktree を最新化しようとしましたが、安全 gate で停止しました。",
            blocker_lines,
        ]
        if dirty_lines:
            sections.append("canonical checkout の未コミット例:\n" + dirty_lines)
        sections.extend(
            [
                "未コミット変更または worktree 側の先行 commit を整理すると、次回 heartbeat で同期できます。",
                f"Report: {workspace_relative(report)}",
            ]
        )
        return "\n\n".join(sections)
    if action == "worker_sync" and item:
        display_name = item.get("display_name") or item.get("workorder_id") or "worker result"
        if item.get("kind") == "staging_release" or str(item.get("workorder_id", "")).startswith("release-staging-"):
            return "\n\n".join(
                [
                    f"route2048 自動化が staging deploy worker の結果を同期しました: {display_name}",
                    "\n".join(
                        [
                            f"status: {item.get('result_status', '-')}",
                            f"queue: {item.get('queue_status', '-')}",
                            f"next: {item.get('next_action', '-')}",
                            f"risk: {item.get('risk', '-')}",
                        ]
                    ),
                    str(item.get("result_summary") or "summary: -"),
                    f"Report: {workspace_relative(report)}",
                    "このメールへの返信は処理されません。判断や承認は Codex App の control-plane スレッドで行ってください。",
                ]
            )
        return "\n\n".join(
            [
                f"route2048 自動化が worker 結果を同期しました: {display_name}",
                "\n".join(
                    [
                        f"status: {item.get('result_status', '-')}",
                        f"queue: {item.get('queue_status', '-')}",
                        f"next: {item.get('next_action', '-')}",
                        f"risk: {item.get('risk', '-')}",
                    ]
                ),
                str(item.get("result_summary") or "summary: -"),
                f"Report: {workspace_relative(report)}",
                "このメールへの返信は処理されません。判断や承認は Codex App の該当スレッドで行ってください。",
            ]
        )
    if action == "release_candidate" and item:
        return "\n\n".join(
            [
                "route2048 自動化が staging deploy 候補を検出しました。",
                "\n".join(
                    [
                        f"develop: {item.get('source_head', '-')}",
                        f"staging: {item.get('target_head', '-')}",
                        f"ahead: {item.get('source_ahead', '-')}",
                    ]
                ),
                "この heartbeat は staging deploy lane を有効化すると、自動で release worker に渡します。",
                f"Report: {workspace_relative(report)}",
            ]
        )
    if action == "release_blocked" and item:
        blockers = item.get("blockers") or []
        blocker_lines = "\n".join(f"- {blocker}" for blocker in blockers) or "- blocker details missing"
        return "\n\n".join(
            [
                "route2048 自動化は staging deploy 候補を検出しましたが、release gate で停止しました。",
                blocker_lines,
                "canonical checkout を clean な develop に戻すか、staging の先行 commit を整理してください。",
                f"Report: {workspace_relative(report)}",
            ]
        )
    if action == "approval_needed":
        return "\n\n".join(
            [
                f"route2048 自動化には、判断待ち finding が {approval_needed_count()} 件あります。",
                "判断待ちの finding は個別に保留し、他に安全な worker result 回収や low/medium finding があれば継続します。",
                "Gmail返信での承認は処理されません。判断や承認は Codex App の control-plane スレッドで行ってください。",
                f"Report: {workspace_relative(report)}",
            ]
        )
    if not item or not dispatch_result:
        return "\n\n".join(
            [
                "route2048 自動化は今回、自動で進められる対象を見つけませんでした。",
                f"Report: {workspace_relative(report)}",
            ]
        )

    owner_area = item.get("dispatch_owner_area") or item.get("owner_area") or "unknown"
    display_name = item.get("display_name") or display_name_for_item(item)
    state_line = "既存 worker に継続投入しました。" if dispatch_result.get("reused_existing_worker") else "新しい worker を起動しました。"
    return "\n\n".join(
        [
            f"route2048 自動化で {owner_area} 領域の worker に1件を渡しました。",
            "\n".join(
                [
                    "内容:",
                    str(item.get("title") or item.get("id") or "-"),
                    "",
                    "状態:",
                    state_line,
                ]
            ),
            "\n".join(
                [
                    "見る場所:",
                    f"Codex App > codex-automation > {display_name}",
                    f"session: {dispatch_result.get('session_id')}",
                ]
            ),
            f"Report: {workspace_relative(report)}",
            "このメールへの返信は処理されません。判断や承認は Codex App の該当スレッドで行ってください。",
        ]
    )


def notify_gmail(
    *,
    action: str,
    item: dict[str, Any] | None,
    dispatch_result: dict[str, Any] | None,
    report: Path,
    send: bool,
    force: bool,
    to_address: str,
) -> dict[str, Any]:
    """Preview or send a control-plane Gmail notification."""

    if action == "no_op" and not force:
        return {"ok": True, "delivery": {"ok": True, "status": "skipped", "reason": "no useful status change"}}
    subject = notification_subject(action, item, dispatch_result)
    body = notification_body(action, item, dispatch_result, report)
    fingerprint = notification_fingerprint(action, item, report)
    deduped = notification_sent(fingerprint) and not force
    configure_gmail_transport_env()
    opsctl = load_opsctl()
    recipient = to_address or opsctl.gmail_recipient_header()
    result: dict[str, Any] = {
        "ok": True,
        "body_preview": body[:2000],
        "deduped": deduped,
        "fingerprint": fingerprint,
        "recipient_configured": bool(recipient),
        "report": workspace_relative(report),
        "send_requested": send,
        "subject": subject,
    }
    if deduped:
        result["delivery"] = {"ok": True, "status": "deduped", "reason": "same notification already sent"}
        return result
    if not send:
        result["delivery"] = {"ok": True, "status": "dry_run", "reason": "pass --send-gmail to deliver via Gmail"}
        return result
    if not recipient:
        raise RuntimeError("Gmail recipient is required. Set --to, ROUTE2048_OPS_GMAIL_TO, or deploy/ops Gmail config.")
    delivery = opsctl.send_gmail_message(
        to_address=recipient,
        subject=subject,
        body=body,
        html_body=html_body_from_text(body, subject=subject),
    )
    result["delivery"] = delivery
    update_notification_state(
        fingerprint,
        {
            "message_id": delivery.get("message_id"),
            "report": workspace_relative(report),
            "sent_at": now_iso(),
            "subject": subject,
            "thread_id": delivery.get("thread_id"),
        },
    )
    return result


def control_run_once(args: argparse.Namespace) -> dict[str, Any]:
    """Run one manual heartbeat-equivalent control-plane step."""

    queue = read_queue()
    unsynced_result_path = next_unsynced_result_path(queue)
    if unsynced_result_path:
        sync_args = argparse.Namespace(
            dry_run=args.dry_run,
            force_sync=False,
            result_file=str(unsynced_result_path),
            workorder_id=None,
            write_report=not args.dry_run,
        )
        sync_payload = worker_sync(sync_args)
        if args.dry_run:
            return {
                "ok": True,
                "mutated": False,
                "action": "worker_sync",
                "result_path": workspace_relative(unsynced_result_path),
                "sync": sync_payload,
            }
        report = resolve_control_path(sync_payload["report_path"]) if sync_payload.get("report_path") else write_worker_sync_report(
            sync_payload["synced"],
            sync_payload["skipped"],
            sync_payload["missing"],
        )
        item = sync_payload["synced"][0] if sync_payload["synced"] else None
        notification = notify_gmail(
            action="worker_sync",
            item=item,
            dispatch_result=None,
            report=report,
            send=args.send_gmail,
            force=args.force_notify,
            to_address=args.to,
        )
        return {
            "ok": True,
            "mutated": sync_payload["mutated"],
            "action": "worker_sync",
            "notification": notification,
            "report_path": workspace_relative(report),
            "sync": sync_payload,
        }
    item = dispatched_without_result_item(queue)
    if item:
        workorder_path = workorder_path_for(item)
        if not workorder_path.exists() and not args.dry_run:
            write_json(workorder_path, build_workorder(item))
        prompt = worker_result_request_prompt(item, workorder_path)
        if args.dry_run:
            return {
                "ok": True,
                "mutated": False,
                "action": "request_worker_result",
                "selected_item": item,
                "workorder_path": workspace_relative(workorder_path),
                "worker_prompt_sha256_16": compact_digest(prompt),
            }
        dispatch_args = argparse.Namespace(
            allow_staging_release=item.get("kind") == "staging_release",
            approval_policy=args.approval_policy,
            display_name=item.get("display_name") or display_name_for_item(item),
            dry_run=False,
            no_reuse=False,
            owner_area=item["dispatch_owner_area"],
            prompt=prompt,
            sandbox=args.sandbox,
            timeout_seconds=args.timeout_seconds,
            workorder_id=item["id"],
        )
        dispatch_result = worker_dispatch(dispatch_args)
        item["attempts"] = int(item.get("attempts", 0)) + 1
        item["display_name"] = dispatch_result["display_name"]
        item["result_request_attempts"] = int(item.get("result_request_attempts", 0)) + 1
        item["result_requested_at"] = now_iso()
        item["reused_existing_worker"] = dispatch_result["reused_existing_worker"]
        item["session_id"] = dispatch_result["session_id"]
        item["status"] = "result_requested"
        item["updated_at"] = now_iso()
        item["workorder_path"] = workspace_relative(workorder_path)
        write_queue(queue)
        report = write_run_report("request_worker_result", item, dispatch_result, ["Requested a missing worker result without touching approval-gated findings."])
        notification = notify_gmail(
            action="request_worker_result",
            item=item,
            dispatch_result=dispatch_result,
            report=report,
            send=args.send_gmail,
            force=args.force_notify,
            to_address=args.to,
        )
        return {
            "ok": True,
            "mutated": True,
            "action": "request_worker_result",
            "notification": notification,
            "report_path": workspace_relative(report),
            "selected_item": item,
            "session_id": dispatch_result["session_id"],
            "reused_existing_worker": dispatch_result["reused_existing_worker"],
            "workorder_path": workspace_relative(workorder_path),
        }

    source_branch = release_config(args.deploy_env)["source_branch"]
    sync_status = product_worktree_status(source_branch)
    sync_action = product_sync_action(sync_status)
    if sync_action:
        sync_item = product_sync_item(sync_status, sync_action)
        if args.dry_run:
            return {
                "ok": True,
                "mutated": False,
                "action": sync_action,
                "product_worktree": sync_status,
                "selected_item": sync_item,
            }
        if sync_action == "product_worktree_sync_blocked":
            record_product_worktree_sync(sync_action, sync_status)
            notes = sync_status.get("blockers", []) or ["Product worktree sync is blocked."]
            report = write_run_report(sync_action, sync_item, None, notes)
            notification = notify_gmail(
                action=sync_action,
                item=sync_item,
                dispatch_result=None,
                report=report,
                send=args.send_gmail,
                force=args.force_notify,
                to_address=args.to,
            )
            return {
                "ok": True,
                "mutated": True,
                "action": sync_action,
                "notification": notification,
                "product_worktree": sync_status,
                "report_path": workspace_relative(report),
                "selected_item": sync_item,
            }

        sync_payload = execute_product_worktree_sync(sync_status)
        sync_item["status"] = "synced"
        sync_item["synced_product_head"] = sync_payload["after_product_head"]
        notes = [
            f"Fast-forwarded {workspace_relative(PRODUCT_ROOT)} from {sync_payload['before_product_head']} to {sync_payload['after_product_head']}.",
            "Stopped after worktree sync; the next heartbeat can evaluate release or investigation work on the current source snapshot.",
        ]
        report = write_run_report(sync_action, sync_item, None, notes)
        notification = notify_gmail(
            action=sync_action,
            item=sync_item,
            dispatch_result=None,
            report=report,
            send=args.send_gmail,
            force=args.force_notify,
            to_address=args.to,
        )
        return {
            "ok": True,
            "mutated": True,
            "action": sync_action,
            "notification": notification,
            "product_worktree": sync_payload["after"],
            "report_path": workspace_relative(report),
            "selected_item": sync_item,
            "sync": {
                "before_product_head": sync_payload["before_product_head"],
                "after_product_head": sync_payload["after_product_head"],
            },
        }

    release_pending = pending_release_queue_item(queue)
    if release_pending:
        return dispatch_queue_item(
            release_pending,
            args,
            action="dispatch_release",
            notes=["Dispatched one pending staging release queue item."],
        )

    release_status_payload, release_item = next_release_candidate(queue, env=args.deploy_env)
    if release_status_payload.get("candidate"):
        if release_status_payload.get("blocked"):
            blocked_item = queue_item_from_release_status(release_status_payload)
            blocked_item["blockers"] = release_status_payload.get("blockers", [])
            if not args.dry_run:
                report = write_run_report("release_blocked", blocked_item, None, blocked_item["blockers"])
                notification = notify_gmail(
                    action="release_blocked",
                    item=blocked_item,
                    dispatch_result=None,
                    report=report,
                    send=args.send_gmail,
                    force=args.force_notify,
                    to_address=args.to,
                )
            else:
                report = None
                notification = None
            return {
                "ok": True,
                "mutated": not args.dry_run,
                "action": "release_blocked",
                "notification": notification,
                "release_status": release_status_payload,
                "report_path": workspace_relative(report) if report else None,
                "selected_item": blocked_item,
            }
        if not release_item:
            return {
                "ok": True,
                "mutated": False,
                "action": "release_already_queued",
                "release_status": release_status_payload,
            }
        if not args.allow_staging_deploy:
            if not args.dry_run:
                report = write_run_report("release_candidate", release_item, None, ["Staging release candidate detected; --allow-staging-deploy was not set."])
                notification = notify_gmail(
                    action="release_candidate",
                    item=release_item,
                    dispatch_result=None,
                    report=report,
                    send=args.send_gmail,
                    force=args.force_notify,
                    to_address=args.to,
                )
            else:
                report = None
                notification = None
            return {
                "ok": True,
                "mutated": not args.dry_run,
                "action": "release_candidate",
                "notification": notification,
                "release_status": release_status_payload,
                "report_path": workspace_relative(report) if report else None,
                "selected_item": release_item,
            }
        if not args.dry_run:
            queue.append(release_item)
            write_queue(queue)
        return dispatch_queue_item(
            release_item,
            args,
            action="dispatch_release",
            notes=["Queued and dispatched a staging release candidate."],
        )

    item = pending_queue_item(queue)
    notes: list[str] = []
    action = "dispatch_pending"
    if not item:
        proposal = next_dispatchable_proposal(queue)
        if not proposal:
            action = "approval_needed" if approval_needed_count() else "no_op"
            report = None
            notification = None
            if not args.dry_run:
                note = (
                    f"No dispatchable legacy finding proposals remain; {approval_needed_count()} approval-needed findings remain."
                    if action == "approval_needed"
                    else "No dispatchable legacy finding proposals remain."
                )
                report = write_run_report(action, None, None, [note])
                notification = notify_gmail(
                    action=action,
                    item=None,
                    dispatch_result=None,
                    report=report,
                    send=args.send_gmail,
                    force=args.force_notify,
                    to_address=args.to,
                )
            return {
                "ok": True,
                "mutated": not args.dry_run,
                "action": action,
                "notification": notification,
                "report_path": workspace_relative(report) if report else None,
            }
        item = queue_item_from_proposal(proposal)
        action = "queue_and_dispatch"
        notes.append("Queued one dispatchable legacy finding proposal.")
        if not args.dry_run:
            queue.append(item)
            write_queue(queue)

    workorder_path = workorder_path_for(item)
    workorder = build_workorder(item)
    prompt = worker_prompt_for_workorder(item, workorder_path)
    dispatch_result = None
    if args.dry_run:
        return {
            "ok": True,
            "mutated": False,
            "action": action,
            "selected_item": item,
            "workorder_path": workspace_relative(workorder_path),
            "worker_prompt_sha256_16": compact_digest(prompt),
        }

    write_json(workorder_path, workorder)
    dispatch_args = argparse.Namespace(
        allow_staging_release=item.get("kind") == "staging_release",
        approval_policy=args.approval_policy,
        display_name=item.get("display_name") or display_name_for_item(item),
        dry_run=False,
        no_reuse=False,
        owner_area=item["dispatch_owner_area"],
        prompt=prompt,
        sandbox=args.sandbox,
        timeout_seconds=args.timeout_seconds,
        workorder_id=item["id"],
    )
    try:
        dispatch_result = worker_dispatch(dispatch_args)
    except BaseException:
        item["attempts"] = int(item.get("attempts", 0)) + 1
        item["status"] = "failed"
        item["updated_at"] = now_iso()
        item["workorder_path"] = workspace_relative(workorder_path)
        write_queue(queue)
        raise

    item["attempts"] = int(item.get("attempts", 0)) + 1
    item["dispatched_at"] = now_iso()
    item["display_name"] = dispatch_result["display_name"]
    item["reused_existing_worker"] = dispatch_result["reused_existing_worker"]
    item["session_id"] = dispatch_result["session_id"]
    item["status"] = "dispatched"
    item["updated_at"] = now_iso()
    item["workorder_path"] = workspace_relative(workorder_path)
    write_queue(queue)
    report = write_run_report(action, item, dispatch_result, notes or ["Dispatched one pending queue item."])
    notification = notify_gmail(
        action=action,
        item=item,
        dispatch_result=dispatch_result,
        report=report,
        send=args.send_gmail,
        force=args.force_notify,
        to_address=args.to,
    )
    return {
        "ok": True,
        "mutated": True,
        "action": action,
        "notification": notification,
        "report_path": workspace_relative(report),
        "selected_item": item,
        "session_id": dispatch_result["session_id"],
        "reused_existing_worker": dispatch_result["reused_existing_worker"],
        "workorder_path": workspace_relative(workorder_path),
    }


def product_sync_command(args: argparse.Namespace) -> dict[str, Any]:
    """Run only the product worktree sync gate."""

    source_branch = release_config(args.deploy_env)["source_branch"]
    status = product_worktree_status(source_branch)
    action = product_sync_action(status) or "product_worktree_current"
    item = product_sync_item(status, action if action != "product_worktree_current" else "product_worktree_sync")
    item["status"] = "current" if action == "product_worktree_current" else item["status"]
    if args.dry_run:
        return {
            "ok": True,
            "mutated": False,
            "action": action,
            "product_worktree": status,
            "selected_item": item,
        }

    if action == "product_worktree_current":
        record_product_worktree_sync(action, status)
        report = write_run_report(action, item, None, ["Automation product worktree is already current."])
        notification = notify_gmail(
            action=action,
            item=item,
            dispatch_result=None,
            report=report,
            send=args.send_gmail,
            force=args.force_notify,
            to_address=args.to,
        )
        return {
            "ok": True,
            "mutated": True,
            "action": action,
            "notification": notification,
            "product_worktree": status,
            "report_path": workspace_relative(report),
            "selected_item": item,
        }

    if action == "product_worktree_sync_blocked":
        record_product_worktree_sync(action, status)
        notes = status.get("blockers", []) or ["Product worktree sync is blocked."]
        report = write_run_report(action, item, None, notes)
        notification = notify_gmail(
            action=action,
            item=item,
            dispatch_result=None,
            report=report,
            send=args.send_gmail,
            force=args.force_notify,
            to_address=args.to,
        )
        return {
            "ok": True,
            "mutated": True,
            "action": action,
            "notification": notification,
            "product_worktree": status,
            "report_path": workspace_relative(report),
            "selected_item": item,
        }

    sync_payload = execute_product_worktree_sync(status)
    item["status"] = "synced"
    item["synced_product_head"] = sync_payload["after_product_head"]
    report = write_run_report(
        action,
        item,
        None,
        [f"Fast-forwarded {workspace_relative(PRODUCT_ROOT)} from {sync_payload['before_product_head']} to {sync_payload['after_product_head']}."],
    )
    notification = notify_gmail(
        action=action,
        item=item,
        dispatch_result=None,
        report=report,
        send=args.send_gmail,
        force=args.force_notify,
        to_address=args.to,
    )
    return {
        "ok": True,
        "mutated": True,
        "action": action,
        "notification": notification,
        "product_worktree": sync_payload["after"],
        "report_path": workspace_relative(report),
        "selected_item": item,
        "sync": {
            "before_product_head": sync_payload["before_product_head"],
            "after_product_head": sync_payload["after_product_head"],
        },
    }


def validate_flag_combination(args: argparse.Namespace) -> None:
    """Fail fast for unsupported CLI flag combinations."""

    if args.command not in {"legacy-import", "product-sync", "release-status", "run-once", "worker-dispatch", "worker-sync"} and args.dry_run:
        raise SystemExit("--dry-run is only valid with legacy-import, product-sync, release-status, run-once, worker-dispatch, or worker-sync")
    if args.command != "legacy-import" and args.compact:
        raise SystemExit("--compact is only valid with legacy-import --dry-run")
    if args.command == "legacy-import" and not args.dry_run:
        raise SystemExit("legacy-import currently supports --dry-run only")
    if args.compact and not args.dry_run:
        raise SystemExit("--compact requires legacy-import --dry-run")
    if args.command == "worker-dispatch":
        if not args.owner_area:
            raise SystemExit("worker-dispatch requires --owner-area")
        if not args.prompt:
            raise SystemExit("worker-dispatch requires --prompt")
        if args.timeout_seconds < 30:
            raise SystemExit("--timeout-seconds must be at least 30")
    if args.command == "worker-retire" and not args.session_id:
        raise SystemExit("worker-retire requires --session-id")
    if args.allow_staging_deploy and args.deploy_env != "staging":
        raise SystemExit("--allow-staging-deploy is only valid with --deploy-env staging")


def worker_list() -> dict[str, Any]:
    """Return worker registry contents."""

    workers = load_workers()
    return {
        "ok": True,
        "workers": workers["workers"],
        "worker_count": len(workers["workers"]),
        "active_workers": len([worker for worker in workers["workers"] if worker.get("status") == "active"]),
    }


def worker_dispatch(args: argparse.Namespace) -> dict[str, Any]:
    """Dispatch a worker turn through the interactive Codex CLI."""

    workers = load_workers()
    owner_area = args.owner_area.strip()
    existing_worker = None if args.no_reuse else find_active_worker(workers, owner_area)
    workorder_id = args.workorder_id or f"manual-{owner_area}-{dt.datetime.now().strftime('%Y%m%d%H%M%S')}"
    done_token = f"{WORKER_DONE_PREFIX}{workorder_id}"
    requested_display_name = str(args.display_name or "").strip()
    display_name = requested_display_name or (existing_worker.get("display_name") if existing_worker else "") or display_name_for_owner(owner_area)
    allow_staging_release = bool(getattr(args, "allow_staging_release", False))
    prompt = build_worker_prompt(args.prompt, done_token, display_name=display_name, allow_staging_release=allow_staging_release)
    argv = build_codex_argv(
        resume_session_id=existing_worker.get("session_id") if existing_worker else None,
        sandbox=args.sandbox,
        approval_policy=args.approval_policy,
    )
    mode = "resume" if existing_worker else "new"
    prompt_digest = compact_digest(prompt)
    dispatch = {
        "mode": mode,
        "owner_area": owner_area,
        "display_name": display_name,
        "workorder_id": workorder_id,
        "done_token": done_token,
        "prompt_sha256_16": prompt_digest,
        "command": redacted_command_display(argv, prompt_digest),
        "cwd": str(WORKSPACE_ROOT.relative_to(WORKSPACE_ROOT) or "."),
        "codex_cd": codex_cd_arg(),
        "dry_run": args.dry_run,
        "allow_staging_release": allow_staging_release,
    }
    if args.dry_run:
        return {"ok": True, "mutated": False, "dispatch": dispatch}

    result = run_interactive_codex(
        argv,
        prompt=prompt,
        done_token=done_token,
        resume_session_id=existing_worker.get("session_id") if existing_worker else None,
        timeout_seconds=args.timeout_seconds,
    )
    timestamp = now_iso()
    thread_registration = register_codex_thread_title(result["session_id"], display_name)
    dispatch.update(
        {
            "dry_run": False,
            "session_id": result["session_id"],
            "duration_seconds": result["duration_seconds"],
            "output_bytes": result["output_bytes"],
            "dispatched_at": timestamp,
            "thread_registration": thread_registration,
        }
    )
    if existing_worker:
        existing_worker["display_name"] = display_name
        existing_worker["last_dispatch_at"] = timestamp
        existing_worker["last_workorder_id"] = workorder_id
        existing_worker.setdefault("dispatches", []).append(dispatch)
    else:
        workers["workers"].append(
            {
                "created_at": timestamp,
                "dispatches": [dispatch],
                "display_name": display_name,
                "last_dispatch_at": timestamp,
                "last_workorder_id": workorder_id,
                "owner_area": owner_area,
                "session_id": result["session_id"],
                "source": "cli",
                "status": "active",
                "worker_kind": "interactive_cli",
            }
        )
    write_json(WORKERS_PATH, workers)
    return {
        "ok": True,
        "mutated": True,
        "dispatch": dispatch,
        "display_name": display_name,
        "session_id": result["session_id"],
        "reused_existing_worker": existing_worker is not None,
        "thread_registration": thread_registration,
    }


def worker_retire(args: argparse.Namespace) -> dict[str, Any]:
    """Mark a worker inactive without deleting its history."""

    workers = load_workers()
    worker = find_worker_by_session(workers, args.session_id)
    if not worker:
        raise SystemExit(f"worker not found for session id {args.session_id}")
    worker["status"] = "retired"
    worker["retired_at"] = now_iso()
    write_json(WORKERS_PATH, workers)
    return {
        "ok": True,
        "mutated": True,
        "session_id": args.session_id,
        "status": "retired",
    }


def validate() -> dict[str, Any]:
    """Validate control-plane files and summarize current state."""

    required = {
        "control_root": CONTROL_ROOT,
        "product_root": PRODUCT_ROOT,
        "canonical_product_root": CANONICAL_PRODUCT_ROOT,
        "state": STATE_PATH,
        "queue": QUEUE_PATH,
        "workers": WORKERS_PATH,
        "workorders": WORKORDERS_ROOT,
    }
    missing = [name for name, path in required.items() if not path.exists()]
    state = read_json(STATE_PATH) if STATE_PATH.exists() else {}
    workers = read_json(WORKERS_PATH) if WORKERS_PATH.exists() else {}
    queue = read_queue()
    if not isinstance(state, dict):
        raise SystemExit("state.json must be a JSON object")
    if not isinstance(workers, dict):
        raise SystemExit("workers/registry.json must be a JSON object")
    pending = [item for item in queue if item.get("status") == "pending"]
    active_workers = [item for item in workers.get("workers", []) if item.get("status") == "active"]
    release_payload = release_status("staging") if CANONICAL_PRODUCT_ROOT.exists() else {}
    product_sync_payload = product_worktree_status("develop") if CANONICAL_PRODUCT_ROOT.exists() and PRODUCT_ROOT.exists() else {}
    return {
        "ok": not missing,
        "control_root": str(CONTROL_ROOT),
        "product_root": str(PRODUCT_ROOT),
        "canonical_product_root": str(CANONICAL_PRODUCT_ROOT),
        "missing": missing,
        "state_status": state.get("status"),
        "legacy_policy": state.get("legacy_policy"),
        "queue_items": len(queue),
        "pending_items": len(pending),
        "workers": len(workers.get("workers", [])),
        "active_workers": len(active_workers),
        "product_worktree": product_sync_payload,
        "release": release_payload,
    }


def main() -> int:
    """Run the CLI."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "validate", "legacy-import", "product-sync", "release-status", "run-once", "worker-dispatch", "worker-list", "worker-retire", "worker-sync"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--owner-area")
    parser.add_argument("--prompt")
    parser.add_argument("--workorder-id")
    parser.add_argument("--timeout-seconds", type=int, default=900)
    parser.add_argument("--sandbox", choices=["read-only", "workspace-write", "danger-full-access"], default="workspace-write")
    parser.add_argument("--approval-policy", choices=["untrusted", "on-request", "never"], default="never")
    parser.add_argument("--no-reuse", action="store_true")
    parser.add_argument("--session-id")
    parser.add_argument("--display-name")
    parser.add_argument("--result-file")
    parser.add_argument("--force-sync", action="store_true")
    parser.add_argument("--send-gmail", action="store_true")
    parser.add_argument("--force-notify", action="store_true")
    parser.add_argument("--to", default="")
    parser.add_argument("--deploy-env", choices=sorted(RELEASE_ENV_CONFIG), default="staging")
    parser.add_argument("--allow-staging-deploy", action="store_true")
    args = parser.parse_args()
    validate_flag_combination(args)
    if args.command == "legacy-import":
        payload = legacy_import_dry_run(compact=args.compact)
    elif args.command == "product-sync":
        payload = product_sync_command(args)
    elif args.command == "release-status":
        payload = release_status(args.deploy_env)
        payload["mutated"] = False
    elif args.command == "run-once":
        payload = control_run_once(args)
    elif args.command == "worker-dispatch":
        payload = worker_dispatch(args)
    elif args.command == "worker-list":
        payload = worker_list()
    elif args.command == "worker-retire":
        payload = worker_retire(args)
    elif args.command == "worker-sync":
        payload = worker_sync(args)
    else:
        payload = validate()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
