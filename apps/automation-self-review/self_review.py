#!/usr/bin/env python3
"""Run approval-gated self-review for codex-automation."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any


CONTROL_ROOT = Path(__file__).resolve().parent
AUTOMATION_ROOT = CONTROL_ROOT.parents[1]
WORKSPACE_ROOT = AUTOMATION_ROOT.parent
ROUTE_CONTROL_ROOT = AUTOMATION_ROOT / "apps" / "route2048"
ROUTE_PRODUCT_ROOT = WORKSPACE_ROOT / "apps" / "route2048"
STATE_PATH = CONTROL_ROOT / "state.json"
REPORTS_ROOT = CONTROL_ROOT / "reports"
PROPOSALS_OPEN_ROOT = CONTROL_ROOT / "proposals" / "open"
NOTIFICATION_STATE_PATH = CONTROL_ROOT / "notification_state.json"
RUNTIME_REPORTS_ENABLED = False
SELF_REVIEW_STATE_REFERENCE = (
    "codex-automation/apps/automation-self-review/state.json, "
    "codex-automation/apps/automation-self-review/proposals/open/, "
    "codex-automation/apps/automation-self-review/notification_state.json"
)
CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser()
AUTOMATIONS_ROOT = CODEX_HOME / "automations"
OPSCTL_PATH = ROUTE_PRODUCT_ROOT / "deploy" / "ops" / "tools" / "opsctl.py"


def now_iso() -> str:
    """Return the current local timestamp."""

    return dt.datetime.now().astimezone().replace(microsecond=0).isoformat()


def run_timestamp() -> str:
    """Return a compact timestamp for report names."""

    return dt.datetime.now().astimezone().strftime("%H%M%S")


def dated_child(root: Path, filename: str) -> Path:
    """Return a dated artifact path."""

    today = dt.datetime.now().astimezone()
    return root / today.strftime("%Y") / today.strftime("%m") / today.strftime("%d") / filename


def workspace_relative(path: Path) -> str:
    """Return workspace-relative path when possible."""

    try:
        return str(path.relative_to(WORKSPACE_ROOT))
    except ValueError:
        return str(path)


def runtime_report_reference_path() -> Path:
    """Return the stable state file used when self-review Markdown reports are retired."""

    return STATE_PATH


def runtime_reference_line(report: Path | None) -> str:
    """Return the operator-facing reference line."""

    if report and not RUNTIME_REPORTS_ENABLED and report == runtime_report_reference_path():
        return f"状態: {SELF_REVIEW_STATE_REFERENCE}"
    if report:
        return f"レポート: {workspace_relative(report)}"
    return f"状態: {SELF_REVIEW_STATE_REFERENCE}"


def write_json(path: Path, payload: Any) -> None:
    """Write JSON atomically."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as tmp_file:
        tmp_file.write(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        tmp_path = Path(tmp_file.name)
    tmp_path.replace(path)


def read_json(path: Path, default: Any) -> Any:
    """Read JSON with a default for missing files."""

    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_text(path: Path, text: str) -> None:
    """Write text atomically."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as tmp_file:
        tmp_file.write(text)
        tmp_path = Path(tmp_file.name)
    tmp_path.replace(path)


def command_output(argv: list[str], *, cwd: Path, ok: bool = False) -> dict[str, Any]:
    """Run a command and return structured output."""

    completed = subprocess.run(argv, cwd=cwd, text=True, capture_output=True, check=False)
    payload = {
        "argv": argv,
        "cwd": workspace_relative(cwd),
        "returncode": completed.returncode,
        "stdout": completed.stdout.strip(),
        "stderr": completed.stderr.strip(),
        "ok": completed.returncode == 0,
    }
    if not ok and completed.returncode != 0:
        message = payload["stderr"] or payload["stdout"] or f"exit status {completed.returncode}"
        raise SystemExit(f"{' '.join(argv)} failed in {workspace_relative(cwd)}: {message}")
    return payload


def command_json(argv: list[str], *, cwd: Path, ok: bool = False) -> dict[str, Any]:
    """Run a JSON command and parse stdout."""

    payload = command_output(argv, cwd=cwd, ok=ok)
    if not payload["ok"]:
        return {"ok": False, "command": payload}
    try:
        parsed = json.loads(str(payload["stdout"] or "{}"))
    except json.JSONDecodeError as exc:
        return {"ok": False, "command": payload, "error": f"invalid json: {exc}"}
    if isinstance(parsed, dict):
        parsed.setdefault("ok", payload["ok"])
        return parsed
    return {"ok": False, "command": payload, "error": "json output was not an object"}


def compact_digest(value: str) -> str:
    """Return a short stable digest."""

    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def git_status(root: Path) -> dict[str, Any]:
    """Return compact git status."""

    if not root.exists():
        return {"ok": False, "root": workspace_relative(root), "missing": True, "entries": []}
    output = command_output(["git", "status", "--short"], cwd=root, ok=True)
    entries = [line for line in str(output.get("stdout") or "").splitlines() if line.strip()]
    branch = command_output(["git", "branch", "--show-current"], cwd=root, ok=True)
    head = command_output(["git", "rev-parse", "HEAD"], cwd=root, ok=True)
    return {
        "ok": output["ok"],
        "root": workspace_relative(root),
        "branch": branch.get("stdout", ""),
        "head": head.get("stdout", ""),
        "dirty": bool(entries),
        "entries": entries,
        "entry_count": len(entries),
    }


def automation_tomls() -> list[dict[str, Any]]:
    """Read local automation definitions."""

    items: list[dict[str, Any]] = []
    for path in sorted(AUTOMATIONS_ROOT.glob("*/automation.toml")):
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - report malformed local state.
            items.append({"path": str(path), "ok": False, "error": str(exc)})
            continue
        items.append(
            {
                "id": data.get("id", path.parent.name),
                "kind": data.get("kind", ""),
                "name": data.get("name", ""),
                "path": str(path),
                "rrule": data.get("rrule", ""),
                "status": data.get("status", ""),
                "target_thread_id": data.get("target_thread_id", ""),
                "ok": True,
            }
        )
    return items


def read_queue_summary() -> dict[str, Any]:
    """Summarize route2048 queue state."""

    path = ROUTE_CONTROL_ROOT / "queue.jsonl"
    statuses: dict[str, int] = {}
    kinds: dict[str, int] = {}
    count = 0
    if not path.exists():
        return {"exists": False, "count": 0, "statuses": statuses, "kinds": kinds}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        count += 1
        statuses[str(item.get("status", ""))] = statuses.get(str(item.get("status", "")), 0) + 1
        kinds[str(item.get("kind", ""))] = kinds.get(str(item.get("kind", "")), 0) + 1
    return {"exists": True, "count": count, "statuses": statuses, "kinds": kinds}


def read_worker_summary() -> dict[str, Any]:
    """Summarize route2048 worker registry."""

    path = ROUTE_CONTROL_ROOT / "workers" / "registry.json"
    payload = read_json(path, {"workers": []})
    workers = payload.get("workers", []) if isinstance(payload, dict) else []
    statuses: dict[str, int] = {}
    for worker in workers:
        statuses[str(worker.get("status", ""))] = statuses.get(str(worker.get("status", "")), 0) + 1
    return {"count": len(workers), "statuses": statuses, "workers": workers}


def notification_summary(path: Path) -> dict[str, Any]:
    """Summarize notification dedupe size."""

    payload = read_json(path, {})
    if not isinstance(payload, dict):
        return {"exists": path.exists(), "entries": 0}
    sent = payload.get("sent", payload)
    return {"exists": path.exists(), "entries": len(sent) if isinstance(sent, dict) else 0}


def workorder_summary() -> dict[str, Any]:
    """Summarize route2048 workorder files."""

    root = ROUTE_CONTROL_ROOT / "workorders"
    files = [path for path in root.glob("*") if path.is_file()] if root.exists() else []
    return {
        "count": len(files),
        "result_count": len([path for path in files if path.name.endswith(".result.json")]),
    }


def proposal_id(kind: str, title: str) -> str:
    """Return a stable proposal id."""

    slug = "".join(ch if ch.isalnum() else "-" for ch in title.lower()).strip("-")
    slug = "-".join(part for part in slug.split("-") if part)[:64] or kind
    return f"{kind}-{compact_digest(kind + ':' + title)}-{slug}"


def build_proposal(
    kind: str,
    title: str,
    summary: str,
    recommendation: str,
    evidence: list[str],
    risk: str = "low",
    *,
    id_title: str | None = None,
) -> dict[str, Any]:
    """Build a proposal object."""

    return {
        "id": proposal_id(kind, id_title or title),
        "kind": kind,
        "title": title,
        "summary": summary,
        "recommendation": recommendation,
        "evidence": evidence,
        "risk": risk,
        "needs_approval": True,
    }


def collect_snapshot() -> dict[str, Any]:
    """Collect self-review evidence."""

    route_status = command_json(["python3", "apps/route2048/control_plane.py", "status", "--json"], cwd=AUTOMATION_ROOT, ok=True)
    route_dry_run = command_json(["python3", "apps/route2048/control_plane.py", "run-once", "--dry-run", "--allow-staging-deploy", "--json"], cwd=AUTOMATION_ROOT, ok=True)
    return {
        "collected_at": now_iso(),
        "git": {
            "codex_automation": git_status(AUTOMATION_ROOT),
            "route2048_canonical": git_status(ROUTE_PRODUCT_ROOT),
            "route2048_product_worktree": git_status(AUTOMATION_ROOT / ".worktrees" / "route2048"),
        },
        "automations": automation_tomls(),
        "route_control_status": route_status,
        "route_control_dry_run": route_dry_run,
        "route_queue": read_queue_summary(),
        "route_workers": read_worker_summary(),
        "route_workorders": workorder_summary(),
        "route_notifications": notification_summary(ROUTE_CONTROL_ROOT / "notification_state.json"),
        "self_notifications": notification_summary(NOTIFICATION_STATE_PATH),
    }


def build_proposals(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Build approval-gated improvement proposals from evidence."""

    proposals: list[dict[str, Any]] = []
    automation_git = snapshot["git"]["codex_automation"]
    entries = list(automation_git.get("entries") or [])
    untracked = [entry[3:] for entry in entries if entry.startswith("?? ")]
    if untracked:
        proposals.append(
            build_proposal(
                "repo-hygiene",
                "codex-automation に未追跡ファイルが残っています",
                "codex-automation に未追跡ファイルがあります。確認後、明示的にコミットするか、保管するか、無視設定に入れるかを決める必要があります。",
                "各ファイルを確認し、対象を絞った整理またはコミット方針を承認してください。広範囲の自動 cleanup は行いません。",
                [f"`{path}`" for path in untracked[:20]],
                risk="low",
                id_title="Untracked codex-automation files need owner decision",
            )
        )

    automations = snapshot.get("automations") or []
    control = [item for item in automations if item.get("id") == "route2048-automation-control-plane-heartbeat"]
    if control and control[0].get("status") != "ACTIVE":
        proposals.append(
            build_proposal(
                "heartbeat-health",
                "route2048 control-plane heartbeat が ACTIVE ではありません",
                "route2048 control-plane heartbeat は存在しますが ACTIVE ではないため、route2048 の自動運用が定期実行されません。",
                "route2048 の自動運用を継続する場合は、heartbeat の有効化を承認してください。",
                [f"status: `{control[0].get('status')}`", f"rrule: `{control[0].get('rrule')}`"],
                risk="medium",
                id_title="route2048 control-plane heartbeat is not active",
            )
        )

    route_status = snapshot.get("route_control_status") or {}
    if not route_status.get("ok"):
        proposals.append(
            build_proposal(
                "route-control-health",
                "route2048 control-plane status の取得に失敗しました",
                "self-review heartbeat が route2048 control-plane の正常な status を取得できませんでした。",
                "route2048 control-plane の health 調査を対象を絞って行うことを承認してください。",
                [json.dumps(route_status, ensure_ascii=False, sort_keys=True)[:800]],
                risk="medium",
                id_title="route2048 control-plane status command failed",
            )
        )

    queue = snapshot.get("route_queue") or {}
    needs_user = int((queue.get("statuses") or {}).get("needs_user", 0))
    if needs_user >= 5:
        proposals.append(
            build_proposal(
                "decision-backlog",
                "route2048 キューに判断待ち項目が複数あります",
                "route2048 control-plane queue に `needs_user` 項目が複数あります。これは runtime 障害ではありませんが、有用な自動化の進捗が埋もれやすくなります。",
                "各項目の内容と推奨判断を Codex App スレッドにまとめて表示する改善を承認してください。",
                [f"needs_user: `{needs_user}`", f"queue_count: `{queue.get('count', 0)}`"],
                risk="low",
                id_title="route2048 queue has multiple user-decision items",
            )
        )

    workorders = snapshot.get("route_workorders") or {}
    if int(workorders.get("count", 0)) >= 50:
        proposals.append(
            build_proposal(
                "state-retention",
                "route2048 workorder directory に保管ルールが必要です",
                "workorder directory が増えており、確認しづらくなる前に承認付きの archive 方針を決める必要があります。",
                "保管設計と dry-run archive command の作成を承認してください。履歴は自動削除しません。",
                [f"workorder_files: `{workorders.get('count')}`"],
                risk="low",
                id_title="route2048 workorder directory needs retention policy",
            )
        )

    return proposals


def proposal_path(proposal: dict[str, Any]) -> Path:
    """Return the open proposal path."""

    return PROPOSALS_OPEN_ROOT / f"{proposal['id']}.md"


def write_proposals(proposals: list[dict[str, Any]], *, dry_run: bool) -> list[dict[str, Any]]:
    """Write or refresh proposal files."""

    written: list[dict[str, Any]] = []
    for proposal in proposals:
        path = proposal_path(proposal)
        proposal["path"] = workspace_relative(path)
        if dry_run:
            continue
        created = not path.exists()
        lines = [
            f"# {proposal['title']}",
            "",
            f"提案ID: `{proposal['id']}`",
            "状態: `open`",
            f"リスク: `{proposal['risk']}`",
            f"承認が必要: `{proposal['needs_approval']}`",
            f"最終確認: {now_iso()}",
            "",
            "## 概要",
            "",
            proposal["summary"],
            "",
            "## 推奨対応",
            "",
            proposal["recommendation"],
            "",
            "## 根拠",
            "",
        ]
        lines.extend(f"- {item}" for item in proposal["evidence"])
        lines.extend(
            [
                "",
                "## 承認",
                "",
                "Codex/ChatGPT のセルフレビュースレッドで自然文で承認してください。例:",
                "",
                f"- `{proposal['id']} を進めて`",
                "",
                "Gmail 返信は通知専用で、承認としては扱いません。",
            ]
        )
        write_text(path, "\n".join(lines) + "\n")
        proposal["created"] = created
        written.append(proposal)
    return written


def report_path() -> Path:
    """Return this run's report path."""

    if not RUNTIME_REPORTS_ENABLED:
        return runtime_report_reference_path()
    return dated_child(REPORTS_ROOT, f"{run_timestamp()}-self-review.md")


def write_report(snapshot: dict[str, Any], proposals: list[dict[str, Any]], *, dry_run: bool) -> Path | None:
    """Write the self-review report."""

    if dry_run:
        return None
    if not RUNTIME_REPORTS_ENABLED:
        return runtime_report_reference_path()
    path = report_path()
    route_action = (snapshot.get("route_control_dry_run") or {}).get("action", "")
    auto_status = next((item for item in snapshot.get("automations", []) if item.get("id") == "route2048-automation-control-plane-heartbeat"), {})
    lines = [
        "# codex-automation セルフレビュー",
        "",
        f"日時: {now_iso()}",
        "",
        "## 概要",
        "",
        f"- 改善提案: {len(proposals)}件",
        f"- route2048 control-plane の dry-run action: `{route_action}`",
        f"- route2048 control-plane heartbeat の状態: `{auto_status.get('status', 'missing')}`",
        f"- codex-automation の未整理 entry: {snapshot['git']['codex_automation'].get('entry_count', 0)}件",
        "",
        "## 提案",
        "",
    ]
    if proposals:
        for proposal in proposals:
            lines.append(f"- `{proposal['id']}`: {proposal['title']} ({proposal.get('path', '')})")
    else:
        lines.append("- なし")
    lines.extend(
        [
            "",
            "## 根拠",
            "",
            "```json",
            json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True),
            "```",
            "",
            "## 運用ルール",
            "",
            "- この run は control-plane 実装、automation TOML、product source、外部 provider state を編集していません。",
            "- 提案の実行には Codex/ChatGPT のセルフレビュースレッドで明示的な承認が必要です。",
        ]
    )
    write_text(path, "\n".join(lines) + "\n")
    return path


def notification_state() -> dict[str, Any]:
    """Read notification state."""

    state = read_json(NOTIFICATION_STATE_PATH, {"sent": {}})
    if not isinstance(state, dict):
        return {"sent": {}}
    if not isinstance(state.get("sent"), dict):
        state["sent"] = {}
    return state


def configure_gmail_env() -> None:
    """Point Gmail transport at route2048 operator-local config when present."""

    gmail_dir = ROUTE_PRODUCT_ROOT / "deploy" / "ops" / ".runtime" / "gmail"
    token_path = gmail_dir / "token.json"
    config_path = gmail_dir / "config.json"
    if token_path.is_file() and not os.environ.get("ROUTE2048_OPS_GMAIL_TOKEN_FILE"):
        os.environ["ROUTE2048_OPS_GMAIL_TOKEN_FILE"] = str(token_path)
    if config_path.is_file() and not os.environ.get("ROUTE2048_OPS_GMAIL_CONFIG_FILE"):
        os.environ["ROUTE2048_OPS_GMAIL_CONFIG_FILE"] = str(config_path)


def load_opsctl() -> Any:
    """Load route2048 Gmail helper module."""

    if not OPSCTL_PATH.is_file():
        raise RuntimeError(f"opsctl.py missing: {workspace_relative(OPSCTL_PATH)}")
    spec = importlib.util.spec_from_file_location("route2048_opsctl_for_self_review", OPSCTL_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load opsctl.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def notification_fingerprint(proposals: list[dict[str, Any]], report: Path | None) -> str:
    """Return notification dedupe key."""

    proposal_ids = ",".join(sorted(proposal["id"] for proposal in proposals))
    report_key = workspace_relative(report) if report else "dry-run"
    return compact_digest(f"{proposal_ids}:{report_key}")


def notification_body(proposals: list[dict[str, Any]], report: Path | None) -> str:
    """Return Japanese notification text."""

    if proposals:
        proposal_lines = "\n".join(f"- {proposal['title']}: `{proposal['id']}`" for proposal in proposals[:6])
        return "\n\n".join(
            [
                f"codex-automation のセルフレビューが改善提案を {len(proposals)} 件検出しました。",
                proposal_lines,
                "自動修正はしていません。判断や承認は Codex/ChatGPT のセルフレビュースレッドで行ってください。",
                runtime_reference_line(report),
            ]
        )
    return "\n\n".join(
        [
            "codex-automation のセルフレビューは異常なしです。",
            "自動修正はしていません。",
            runtime_reference_line(report),
        ]
    )


def html_body_from_text(text: str, *, subject: str) -> str:
    """Render a small HTML mail body."""

    blocks = []
    for block in text.split("\n\n"):
        lines = [html.escape(line) for line in block.splitlines()]
        blocks.append("<p>" + "<br>".join(lines) + "</p>")
    return (
        "<html><head>"
        f"<title>{html.escape(subject)}</title></head>"
        '<body style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;line-height:1.65;color:#101828;">'
        + "".join(blocks)
        + "</body></html>"
    )


def notify_gmail(proposals: list[dict[str, Any]], report: Path | None, *, send: bool, force: bool, to_address: str) -> dict[str, Any]:
    """Preview or send Gmail notification."""

    subject = f"[codex-automation] セルフレビュー: 提案 {len(proposals)}件" if proposals else "[codex-automation] セルフレビュー: 異常なし"
    body = notification_body(proposals, report)
    fingerprint = notification_fingerprint(proposals, report)
    state = notification_state()
    if not force and fingerprint in state.get("sent", {}):
        return {"ok": True, "status": "deduped", "subject": subject}
    result: dict[str, Any] = {
        "ok": True,
        "status": "preview",
        "subject": subject,
        "body_preview": body,
        "fingerprint": fingerprint,
    }
    if not send:
        result["delivery"] = {"ok": True, "status": "dry_run", "reason": "pass --send-gmail to deliver via Gmail"}
        return result
    configure_gmail_env()
    opsctl = load_opsctl()
    recipient = to_address or opsctl.gmail_recipient_header()
    if not recipient:
        raise RuntimeError("Gmail recipient is required. Set --to or Gmail config.")
    delivery = opsctl.send_gmail_message(
        to_address=recipient,
        subject=subject,
        body=body,
        html_body=html_body_from_text(body, subject=subject),
    )
    state.setdefault("sent", {})[fingerprint] = {
        "sent_at": now_iso(),
        "subject": subject,
        "report": workspace_relative(report) if report else "",
        "delivery": delivery,
    }
    write_json(NOTIFICATION_STATE_PATH, state)
    result["status"] = "sent"
    result["delivery"] = delivery
    return result


def update_state(snapshot: dict[str, Any], proposals: list[dict[str, Any]], report: Path | None, *, dry_run: bool) -> None:
    """Persist the latest self-review state."""

    if dry_run:
        return
    state = read_json(STATE_PATH, {})
    if not isinstance(state, dict):
        state = {}
    state.update(
        {
            "status": "active_self_review",
            "updated_at": now_iso(),
            "last_report": workspace_relative(report) if report else "",
            "last_proposal_count": len(proposals),
            "last_route_control_action": (snapshot.get("route_control_dry_run") or {}).get("action", ""),
        }
    )
    write_json(STATE_PATH, state)


def run_once(args: argparse.Namespace) -> dict[str, Any]:
    """Run one self-review pass."""

    snapshot = collect_snapshot()
    proposals = build_proposals(snapshot)
    written = write_proposals(proposals, dry_run=args.dry_run)
    report = write_report(snapshot, proposals, dry_run=args.dry_run)
    update_state(snapshot, proposals, report, dry_run=args.dry_run)
    notification = notify_gmail(
        proposals,
        report,
        send=args.send_gmail and not args.dry_run,
        force=args.force_notify,
        to_address=args.to,
    )
    return {
        "ok": True,
        "mutated": not args.dry_run,
        "dry_run": args.dry_run,
        "proposal_count": len(proposals),
        "proposals": proposals,
        "written_proposals": written,
        "report_path": workspace_relative(report) if report else None,
        "route_control_dry_run_action": (snapshot.get("route_control_dry_run") or {}).get("action", ""),
        "notification": notification,
    }


def status() -> dict[str, Any]:
    """Return current self-review status."""

    return {
        "ok": True,
        "control_root": str(CONTROL_ROOT),
        "state": read_json(STATE_PATH, {}),
        "open_proposals": sorted(workspace_relative(path) for path in PROPOSALS_OPEN_ROOT.glob("*.md")),
        "notification_state": notification_summary(NOTIFICATION_STATE_PATH),
    }


def main() -> int:
    """CLI entrypoint."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["run-once", "status"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--send-gmail", action="store_true")
    parser.add_argument("--force-notify", action="store_true")
    parser.add_argument("--to", default="")
    args = parser.parse_args()
    payload = run_once(args) if args.command == "run-once" else status()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
