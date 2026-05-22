#!/usr/bin/env python3
"""Operate the route2048 automation control plane."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any


CONTROL_ROOT = Path(__file__).resolve().parent
WORKSPACE_ROOT = CONTROL_ROOT.parents[2]
AUTOMATION_ROOT = CONTROL_ROOT.parents[1]
PRODUCT_ROOT = AUTOMATION_ROOT / ".worktrees" / "route2048"
CANONICAL_PRODUCT_ROOT = WORKSPACE_ROOT / "apps" / "route2048"
STATE_PATH = CONTROL_ROOT / "state.json"
QUEUE_PATH = CONTROL_ROOT / "queue.jsonl"
WORKERS_PATH = CONTROL_ROOT / "workers" / "registry.json"
WORKORDERS_ROOT = CONTROL_ROOT / "workorders"
REPORTS_ROOT = CONTROL_ROOT / "reports"
LEGACY_FINDINGS_ROOT = PRODUCT_ROOT / "reports" / "autonomous-audit" / "findings"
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


def now_iso() -> str:
    """Return the current local timestamp in ISO-8601 format."""

    return dt.datetime.now().astimezone().replace(microsecond=0).isoformat()


def compact_digest(value: str) -> str:
    """Return a short stable digest for registry audit fields."""

    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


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


def redacted_command_display(argv: list[str], prompt_digest: str) -> str:
    """Format a Codex worker command without storing the full prompt."""

    return command_display([*argv[:-1], f"<prompt sha256_16={prompt_digest}>"])


def strip_terminal_output(output: str) -> str:
    """Remove terminal controls from captured TUI output."""

    without_ansi = ANSI_RE.sub("", output)
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", without_ansi)


def codex_cd_arg() -> str:
    """Return the workspace-relative Codex automation root."""

    return str(AUTOMATION_ROOT.relative_to(WORKSPACE_ROOT))


def build_worker_prompt(user_prompt: str, done_token: str) -> str:
    """Wrap a worker prompt with control-plane boundaries and completion sentinel."""

    return "\n".join(
        [
            "You are a route2048 automation worker controlled by the automation control plane.",
            "",
            "Boundaries:",
            "- Keep control-plane state and reports under codex-automation/apps/route2048.",
            "- Keep product investigation and edits under codex-automation/.worktrees/route2048.",
            "- Do not edit apps/route2048 unless the workorder is an explicit promotion or merge task.",
            "- Stop and ask before touching auth, security, payments, billing, deploy, provider state, DB schema, migrations, secrets, dependency updates, destructive cleanup, broad refactors, cross-service behavior, or ambiguous product/UX specifications.",
            "- Do not deploy, run Docker, run migrations, destroy resources, change Auth0, change secrets, mutate provider state, stage, commit, or push.",
            "",
            "Task:",
            user_prompt.strip(),
            "",
            "When this turn is complete, end your final answer with this exact line:",
            done_token,
        ]
    )


def build_codex_argv(
    prompt: str,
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
        return [*base, "resume", resume_session_id, prompt]
    return [*base, prompt]


def run_interactive_codex(
    argv: list[str],
    *,
    done_token: str,
    resume_session_id: str | None,
    timeout_seconds: int,
) -> dict[str, Any]:
    """Run interactive Codex through Expect and close it after the sentinel."""

    expect_path = shutil.which("expect")
    if not expect_path:
        raise SystemExit("worker-dispatch requires the `expect` command")
    started_at = time.monotonic()
    script = r"""
set timeout [lindex $argv 0]
set done_token [lindex $argv 1]
set cmd [lrange $argv 2 end]
set transcript ""
set idle_timeout 45
set exit_sent 0
set timeout $idle_timeout
set stty_init "rows 24 columns 80"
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
        try:
            completed = subprocess.run(
                [expect_path, script_path, str(timeout_seconds), done_token, *argv],
                cwd=WORKSPACE_ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=timeout_seconds + 30,
                check=False,
            )
        finally:
            Path(script_path).unlink(missing_ok=True)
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
            "status": "pending",
            "updated_at": timestamp,
        }
    )
    return item


def pending_queue_item(queue: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the oldest pending queue item."""

    for item in queue:
        if item.get("status") == "pending":
            return item
    return None


def workorder_path_for(item: dict[str, Any]) -> Path:
    """Return the deterministic workorder path for a queue item."""

    return WORKORDERS_ROOT / f"{item['id']}.json"


def build_workorder(item: dict[str, Any]) -> dict[str, Any]:
    """Build a workorder for a focused worker investigation."""

    return {
        "created_at": now_iso(),
        "id": item["id"],
        "kind": "legacy_finding_revalidation",
        "owner_area": item["dispatch_owner_area"],
        "queue_item": item,
        "safety": {
            "allow_product_edits": False,
            "allowed_root": "codex-automation/.worktrees/route2048",
            "forbidden": [
                "auth/security/payments/billing/deploy/provider/DB/secret/dependency/destructive/broad-refactor/spec changes",
                "Docker, migrations, deploy, provider state, stage, commit, push",
            ],
        },
    }


def worker_prompt_for_workorder(item: dict[str, Any], workorder_path: Path) -> str:
    """Build a read-only worker prompt for a queued workorder."""

    return "\n".join(
        [
            "Run one route2048 control-plane workorder as a read-only investigation.",
            "",
            f"Workorder: {workspace_relative(workorder_path)}",
            f"Finding: {item['source_path']}",
            f"Title: {item['title']}",
            f"Owner area: {item['dispatch_owner_area']}",
            "",
            "Instructions:",
            "- Read the workorder JSON and the finding file.",
            "- Read only the source or test files needed to decide whether the finding is still valid.",
            "- Do not edit files, stage, commit, push, deploy, run Docker, run migrations, touch secrets, or mutate provider state.",
            "- If the finding looks approval-gated or ambiguous, stop and say what approval or decision is needed.",
            "- End with a concise Japanese status: still valid or stale, likely fix boundary, focused verification command, and recommended next status.",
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


def control_run_once(args: argparse.Namespace) -> dict[str, Any]:
    """Run one manual heartbeat-equivalent control-plane step."""

    queue = read_queue()
    item = pending_queue_item(queue)
    notes: list[str] = []
    action = "dispatch_pending"
    if not item:
        proposal = next_dispatchable_proposal(queue)
        if not proposal:
            report = None
            if not args.dry_run:
                report = write_run_report("no_op", None, None, ["No dispatchable legacy finding proposals remain."])
            return {
                "ok": True,
                "mutated": not args.dry_run,
                "action": "no_op",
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
        approval_policy=args.approval_policy,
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
    item["reused_existing_worker"] = dispatch_result["reused_existing_worker"]
    item["session_id"] = dispatch_result["session_id"]
    item["status"] = "dispatched"
    item["updated_at"] = now_iso()
    item["workorder_path"] = workspace_relative(workorder_path)
    write_queue(queue)
    report = write_run_report(action, item, dispatch_result, notes or ["Dispatched one pending queue item."])
    return {
        "ok": True,
        "mutated": True,
        "action": action,
        "report_path": workspace_relative(report),
        "selected_item": item,
        "session_id": dispatch_result["session_id"],
        "reused_existing_worker": dispatch_result["reused_existing_worker"],
        "workorder_path": workspace_relative(workorder_path),
    }


def validate_flag_combination(args: argparse.Namespace) -> None:
    """Fail fast for unsupported CLI flag combinations."""

    if args.command not in {"legacy-import", "run-once", "worker-dispatch"} and args.dry_run:
        raise SystemExit("--dry-run is only valid with legacy-import, run-once, or worker-dispatch")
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
    prompt = build_worker_prompt(args.prompt, done_token)
    argv = build_codex_argv(
        prompt,
        resume_session_id=existing_worker.get("session_id") if existing_worker else None,
        sandbox=args.sandbox,
        approval_policy=args.approval_policy,
    )
    mode = "resume" if existing_worker else "new"
    prompt_digest = compact_digest(prompt)
    dispatch = {
        "mode": mode,
        "owner_area": owner_area,
        "workorder_id": workorder_id,
        "done_token": done_token,
        "prompt_sha256_16": prompt_digest,
        "command": redacted_command_display(argv, prompt_digest),
        "cwd": str(WORKSPACE_ROOT.relative_to(WORKSPACE_ROOT) or "."),
        "codex_cd": codex_cd_arg(),
        "dry_run": args.dry_run,
    }
    if args.dry_run:
        return {"ok": True, "mutated": False, "dispatch": dispatch}

    result = run_interactive_codex(
        argv,
        done_token=done_token,
        resume_session_id=existing_worker.get("session_id") if existing_worker else None,
        timeout_seconds=args.timeout_seconds,
    )
    timestamp = now_iso()
    dispatch.update(
        {
            "dry_run": False,
            "session_id": result["session_id"],
            "duration_seconds": result["duration_seconds"],
            "output_bytes": result["output_bytes"],
            "dispatched_at": timestamp,
        }
    )
    if existing_worker:
        existing_worker["last_dispatch_at"] = timestamp
        existing_worker["last_workorder_id"] = workorder_id
        existing_worker.setdefault("dispatches", []).append(dispatch)
    else:
        workers["workers"].append(
            {
                "created_at": timestamp,
                "dispatches": [dispatch],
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
        "session_id": result["session_id"],
        "reused_existing_worker": existing_worker is not None,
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
    }


def main() -> int:
    """Run the CLI."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "validate", "legacy-import", "run-once", "worker-dispatch", "worker-list", "worker-retire"])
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
    args = parser.parse_args()
    validate_flag_combination(args)
    if args.command == "legacy-import":
        payload = legacy_import_dry_run(compact=args.compact)
    elif args.command == "run-once":
        payload = control_run_once(args)
    elif args.command == "worker-dispatch":
        payload = worker_dispatch(args)
    elif args.command == "worker-list":
        payload = worker_list()
    elif args.command == "worker-retire":
        payload = worker_retire(args)
    else:
        payload = validate()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
