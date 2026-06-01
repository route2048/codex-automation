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
import signal
import sqlite3
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any


CONTROL_ROOT = Path(__file__).resolve().parent
WORKSPACE_ROOT = CONTROL_ROOT.parents[2]
AUTOMATION_ROOT = CONTROL_ROOT.parents[1]
PRODUCT_ROOT = AUTOMATION_ROOT / ".worktrees" / "route2048"
CANONICAL_PRODUCT_ROOT = WORKSPACE_ROOT / "apps" / "route2048"
PRODUCT_WORKTREE_BRANCH = "codex/automation-route2048"
RELEASE_WORKER_WRITABLE_ROOTS = (CANONICAL_PRODUCT_ROOT,)
STATE_PATH = CONTROL_ROOT / "state.json"
QUEUE_PATH = CONTROL_ROOT / "queue.jsonl"
WORKERS_PATH = CONTROL_ROOT / "workers" / "registry.json"
WORKER_RUNS_ROOT = CONTROL_ROOT / "workers" / "runs"
WORKORDERS_ROOT = CONTROL_ROOT / "workorders"
REPORTS_ROOT = CONTROL_ROOT / "reports"
APPROVALS_PATH = CONTROL_ROOT / "approvals.json"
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
DECISION_WORKORDER_KIND = "legacy_finding_decision"
APPROVAL_PACKAGE_WORKORDER_KIND = "operator_approved_package"
PRODUCT_DIRTY_PACKAGE_ITEM_KIND = "product_worktree_dirty_group"
RESULT_STATUS_TO_QUEUE_STATUS = {
    "approval_required": "needs_user",
    "discovery_findings": "needs_user",
    "discovery_no_findings": "close_candidate",
    "failed": "failed",
    "fix_blocked": "needs_user",
    "fix_committed": "commit_ready",
    "merge_blocked": "needs_user",
    "merge_resolved": "commit_ready",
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
    "fixed",
    "fix_with_worker",
    "merge_to_develop",
    "more_investigation",
    "no_action",
    "retry_deploy",
    "safe_fix_candidate",
}
RESULT_NEXT_ACTIONS = {"ask_user", "close_candidate", "fix_with_worker", "merge_to_develop", "monitor", "no_action", "requeue_investigation", "retry_deploy"}
RESULT_RISKS = {"low", "medium", "high", "unknown"}
WORKER_WAITING_STATUS = "waiting_for_user"
UNAVAILABLE_WORKER_STATUSES = {"running", "needs_attention", WORKER_WAITING_STATUS}
READ_UNAVAILABLE_WORKER_STATUSES = {"running", "needs_attention"}
ACTIVE_DISCOVERY_STATUSES = {"pending", "dispatched", "result_requested"}
WORKER_START_THREAD_KNOWN = "thread_known"
WORKER_START_UNTRACKED = "runner_started_without_session"
WORKER_START_COMPLETED = "worker_completed"
WORKER_START_RESULT_ONLY_COMPLETED = "result_only_completed"
WORKER_STATUS_RESULT_ONLY_COMPLETED = "result_only_completed"
MERGE_RESOLUTION_KIND = "product_worktree_merge_resolution"
WORKER_NETWORK_DNS_HOSTS = (
    "sts.ap-southeast-1.amazonaws.com",
    "route2048-stg-deploy-state.s3.ap-southeast-1.amazonaws.com",
)
WORKER_NETWORK_AWS_REGION = "ap-southeast-1"
WORKER_NETWORK_S3_BUCKET = "route2048-stg-deploy-state"
WORKER_NETWORK_S3_STATE_KEY = "envs/staging/state/current.json"
WORKER_NETWORK_PREFLIGHT_FAILED = "network_preflight_failed"
WORKER_NETWORK_CONFIG_OVERRIDE = "sandbox_workspace_write.network_access=true"
MAX_FINDINGS_PER_FIX_WORKORDER = 3
DEFAULT_MAX_DECISION_DISPATCHES = 1
DEFAULT_MAX_DISCOVERY_DISPATCHES = 4
DEFAULT_MAX_MANAGEMENT_ACTIONS = 16
DEFAULT_MAX_WORKER_DISPATCHES = 6
DISCOVERY_PLANNER_MAX_CANDIDATES = 12
DISCOVERY_PLANNER_TIMEOUT_SECONDS = 90
DISCOVERY_PLANNER_VERSION = "discovery-planner-llm-v1"
DISCOVERY_PLANNER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "selected_ids": {
            "type": "array",
            "items": {"type": "string"},
        },
        "reason_ja": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
    "required": ["selected_ids", "reason_ja", "confidence"],
}
MAX_APPROVAL_PACKAGE_ITEMS = 8
READ_STALE_NEEDS_ATTENTION_HOURS = 12
RETENTION_REPORT_KEEP_DAYS = 14
RETENTION_WORKER_RUN_KEEP_DAYS = 7
RETENTION_ARCHIVE_ROOT = AUTOMATION_ROOT / ".archive" / "route2048-runtime-retention"
RUNTIME_REPORTS_ENABLED = False
RUNTIME_STATE_REFERENCE = (
    "codex-automation/apps/route2048/state.json, "
    "codex-automation/apps/route2048/queue.jsonl, "
    "codex-automation/apps/route2048/workorders/, "
    "codex-automation/apps/route2048/workers/registry.json"
)
ROLLOUT_MESSAGE_TAIL_BYTES = 2 * 1024 * 1024
MAX_WORKER_ARCHIVES_PER_RUN = 24
PRODUCT_WORKTREE_DIRTY_ONLY_BLOCKER = "automation product worktree has uncommitted changes"
PRODUCT_WORKTREE_RELEASE_NON_BLOCKING_BLOCKERS = {PRODUCT_WORKTREE_DIRTY_ONLY_BLOCKER}
CLOSED_QUEUE_STATUSES = {
    "closed",
    "closed_by_cleanup",
    "closed_by_user",
    "completed",
    "done",
    "superseded",
}
MANUAL_ARCHIVE_QUEUE_BACKLOG_STATUS = "needs_user"
MANUAL_ARCHIVE_RETIRE_STATUS = "retired_by_manual_archive"
STALE_DECISION_REVALIDATION_KINDS = {"legacy_finding_import", "discovery_scan"}
PROTECTED_THREAD_IDS = {
    "019e49f1-d13d-72e0-93f7-2eda2e345376",
    "019e53e5-688b-7003-8da3-5eee69a056bc",
}
THREAD_CLOSURE_PHRASES = (
    "もう終わ",
    "もう終了",
    "終了した",
    "終了で",
    "終わってる",
    "終わりました",
    "完了した",
    "完了しました",
    "実装済み",
    "修正済み",
    "対応済み",
    "閉じて",
    "アーカイブして",
    "archive this",
    "done",
    "finished",
    "completed",
)
THREAD_KEEP_PHRASES = (
    "まだ",
    "続けて",
    "再開",
    "質問",
    "承認",
    "待って",
    "保留",
    "don't archive",
    "do not archive",
)
RISK_SORT_ORDER = {"low": 0, "medium": 1, "unknown": 2, "high": 3}
EFFORT_SORT_ORDER = {"low": 0, "medium": 1, "unknown": 2, "high": 3}
DEFAULT_WORKER_LANE_BY_OWNER = {
    "client": "client-app-routes",
    "control-plane": "control-plane",
    "deploy": "deploy-release-contract",
    "docs": "docs-operator-contract",
    "git": "git-hygiene",
    "main": "main-api-contracts",
    "payments": "payments-plan-billing",
    "release": "release-staging",
    "runtime": "runtime-session-orchestration",
}
WORKER_LANES = (
    {
        "id": "runtime-session-orchestration",
        "owner_area": "runtime",
        "conflict_key": "runtime/session-orchestration",
        "label": "runtime session orchestration",
        "paths": ["container/session-orchestrator", "container/session-runtime", "container/main/api/v1/app/src/app/services/agent_runtime"],
        "keywords": ["runtime", "session", "orchestrator", "job state", "agent runtime"],
    },
    {
        "id": "deploy-release-contract",
        "owner_area": "deploy",
        "conflict_key": "deploy/release-contract",
        "label": "deploy release contract",
        "paths": ["deploy", "reports", "container"],
        "keywords": ["deploy", "release", "staging", "provider", "manifest", "fly", "cloudfront", "api gateway"],
    },
    {
        "id": "main-agent-runtime",
        "owner_area": "main",
        "conflict_key": "main/agent-runtime",
        "label": "main agent runtime",
        "paths": [
            "container/main/api/v1/app/src/app/routers/agent_runtime",
            "container/main/api/v1/app/src/app/services/agent_runtime",
            "container/main/api/v1/app/src/app/services/worker_dispatch",
            "container/main/api/v1/app/tests/contract/runtime",
        ],
        "keywords": ["agent runtime", "runtime", "session", "worker_dispatch", "copilot", "launch"],
    },
    {
        "id": "main-chat-artifacts",
        "owner_area": "main",
        "conflict_key": "main/chat-artifacts",
        "label": "main chat and artifacts",
        "paths": [
            "container/main/api/v1/app/src/app/routers/chat",
            "container/main/api/v1/app/src/app/routers/chat_api",
            "container/main/api/v1/app/src/app/routers/artifacts",
            "container/main/api/v1/app/src/app/services/chat_api",
            "container/main/api/v1/app/src/app/services/artifacts",
            "container/main/api/v1/app/src/app/services/llm",
            "container/main/api/v1/app/tests/contract/chat",
        ],
        "keywords": ["chat", "artifact", "llm", "stream", "message", "conversation"],
    },
    {
        "id": "main-quota-usage",
        "owner_area": "main",
        "conflict_key": "main/quota-usage",
        "label": "main quota and usage",
        "paths": [
            "container/main/api/v1/app/src/app/routers/usage",
            "container/main/api/v1/app/src/app/routers/plan",
            "container/main/api/v1/app/src/app/routers/user",
            "container/main/api/v1/app/src/app/services/projects",
            "container/main/api/v1/app/src/shared",
        ],
        "keywords": ["quota", "usage", "limit", "plan", "entitlement", "subscription"],
    },
    {
        "id": "main-projects-sources",
        "owner_area": "main",
        "conflict_key": "main/projects-sources",
        "label": "main projects and sources",
        "paths": [
            "container/main/api/v1/app/src/app/routers/projects",
            "container/main/api/v1/app/src/app/routers/sources",
            "container/main/api/v1/app/src/app/routers/discover",
            "container/main/api/v1/app/src/app/services/projects",
            "container/main/api/v1/app/src/app/services/sources",
            "container/main/api/v1/app/src/app/services/discover",
            "container/main/api/v1/app/src/app/services/planning",
        ],
        "keywords": ["project", "source", "discover", "planning", "snapshot", "skill"],
    },
    {
        "id": "main-api-contracts",
        "owner_area": "main",
        "conflict_key": "main/api-contracts",
        "label": "main API contracts",
        "paths": ["container/main/api/v1/app/src/app/routers", "container/main/api/v1/app/src/app/services", "container/shared"],
        "keywords": ["main", "api", "contract", "router", "schema", "response"],
    },
    {
        "id": "client-native-shell",
        "owner_area": "client",
        "conflict_key": "client/native-shell",
        "label": "client native shell",
        "paths": ["client/src-tauri"],
        "keywords": ["tauri", "desktop", "native", "ios", "android", "icon", "updater"],
    },
    {
        "id": "client-public-site",
        "owner_area": "client",
        "conflict_key": "client/public-site",
        "label": "client public site",
        "paths": ["client/src/app/(public)", "client/src/public"],
        "keywords": ["public", "landing", "legal", "marketing", "localized"],
    },
    {
        "id": "client-app-routes",
        "owner_area": "client",
        "conflict_key": "client/app-routes",
        "label": "client app routes",
        "paths": ["client/src/app/(app)", "client/src/components", "client/src/lib", "client/src/services", "client/src/shared"],
        "keywords": ["client", "ui", "route", "component", "reader", "settings", "search"],
    },
    {
        "id": "payments-plan-billing",
        "owner_area": "payments",
        "conflict_key": "payments/plan-billing",
        "label": "payments plan and billing",
        "paths": ["container/payments", "container/main/api/v1/app/src/app/routers/plan", "container/main/api/v1/app/src/app/routers/usage"],
        "keywords": ["payments", "billing", "stripe", "portal", "plan catalog", "webhook", "quota"],
    },
    {
        "id": "docs-operator-contract",
        "owner_area": "docs",
        "conflict_key": "docs/operator-contract",
        "label": "docs operator contract",
        "paths": ["deploy", "reports", "specs", "tasks"],
        "keywords": ["docs", "operator", "handoff", "report", "spec", "task"],
    },
    {
        "id": "git-hygiene",
        "owner_area": "git",
        "conflict_key": "git/hygiene",
        "label": "git hygiene",
        "paths": [".gitignore", "client/.gitignore", "reports", "output", ".playwright-cli", "client/src-tauri/gen"],
        "keywords": ["git", "tracked", "untracked", "ignored", "generated", "playwright", "hygiene"],
    },
    {
        "id": "git-merge-resolution",
        "owner_area": "git",
        "conflict_key": "git/merge-resolution",
        "label": "git merge resolution",
        "paths": [".", "client", "container", "deploy", "reports", "specs", "tasks"],
        "keywords": ["merge", "conflict", "dirty overlap", "integration", "worktree", "develop"],
    },
    {
        "id": "release-staging",
        "owner_area": RELEASE_OWNER_AREA,
        "conflict_key": "release/staging",
        "label": "release staging",
        "paths": ["deploy", "reports"],
        "keywords": ["release", "staging", "deploy"],
    },
    {
        "id": "control-plane",
        "owner_area": "control-plane",
        "conflict_key": "control-plane",
        "label": "control plane",
        "paths": ["codex-automation/apps/route2048"],
        "keywords": ["control-plane", "automation"],
    },
)
WORKER_LANES_BY_ID = {str(lane["id"]): lane for lane in WORKER_LANES}
DISCOVERY_AREAS = (
    {
        "owner_area": "runtime",
        "worker_lane": "runtime-session-orchestration",
        "title": "runtime と session orchestration の新規問題探索",
        "focus": [
            "session-orchestrator and session-runtime contract drift",
            "agent runtime state loss, retry gaps, and prompt/context truncation",
            "server-managed runtime lifecycle and job-state correctness",
        ],
        "paths": ["container/session-orchestrator", "container/session-runtime", "container/main/api/v1/app/services/agent_runtime"],
    },
    {
        "owner_area": "deploy",
        "worker_lane": "deploy-release-contract",
        "title": "deploy contract と release lane の新規問題探索",
        "focus": [
            "manifest/docs/provider drift",
            "release gate gaps and stale deploy state assumptions",
            "retired provider residue that can affect staging/prod operations",
        ],
        "paths": ["deploy", "reports", "container"],
    },
    {
        "owner_area": "main",
        "worker_lane": "main-agent-runtime",
        "title": "main agent-runtime の新規問題探索",
        "focus": [
            "agent runtime route/service contract drift",
            "server-managed runtime state loss and retry gaps",
            "worker dispatch paths that swallow or misreport failures",
        ],
        "paths": WORKER_LANES_BY_ID["main-agent-runtime"]["paths"],
    },
    {
        "owner_area": "main",
        "worker_lane": "main-quota-usage",
        "title": "main quota / usage contract の新規問題探索",
        "focus": [
            "usage/quota bypasses and swallowed background failures",
            "plan or entitlement semantics that silently fall back",
            "API route contracts that accept unsupported quota modes",
        ],
        "paths": WORKER_LANES_BY_ID["main-quota-usage"]["paths"],
    },
    {
        "owner_area": "main",
        "worker_lane": "main-chat-artifacts",
        "title": "main chat / artifacts contract の新規問題探索",
        "focus": [
            "chat and LLM streaming paths that buffer or lose state",
            "artifact generation contracts that return partial schemas",
            "conversation and artifact ownership drift",
        ],
        "paths": WORKER_LANES_BY_ID["main-chat-artifacts"]["paths"],
    },
    {
        "owner_area": "client",
        "worker_lane": "client-app-routes",
        "title": "client app route contract の新規問題探索",
        "focus": [
            "client API helpers that do not match backend contracts",
            "protected app routes and shared UI surfaces that are unwired",
            "missing focused tests for client route contracts",
        ],
        "paths": WORKER_LANES_BY_ID["client-app-routes"]["paths"],
    },
    {
        "owner_area": "client",
        "worker_lane": "client-native-shell",
        "title": "client native shell contract の新規問題探索",
        "focus": [
            "Tauri/native source-of-truth drift",
            "generated native resources that diverge from tracked source assets",
            "desktop/mobile release-channel wiring gaps",
        ],
        "paths": WORKER_LANES_BY_ID["client-native-shell"]["paths"],
    },
    {
        "owner_area": "payments",
        "worker_lane": "payments-plan-billing",
        "title": "payments と plan catalog contract の新規問題探索",
        "focus": [
            "plan catalog drift between payments and main",
            "billing portal, webhook, and quota sync failure paths",
            "silent fallbacks that can change user entitlement semantics",
        ],
        "paths": ["container/payments", "container/main/api/v1/app"],
    },
    {
        "owner_area": "docs",
        "worker_lane": "docs-operator-contract",
        "title": "documentation と operator contract drift の新規問題探索",
        "focus": [
            "docs that contradict active manifests or scripts",
            "handoff reports that point operators to retired flows",
            "missing operator-facing explanation for current control-plane behavior",
        ],
        "paths": ["deploy", "reports", "specs", "tasks"],
    },
)
USER_MESSAGE_JA_SCHEMA = (
    "natural Japanese operator message; free prose, not a rigid template; avoid raw status names, "
    "workorder ids, and result paths unless they genuinely help the human decision"
)
USER_MESSAGE_JA_PROMPT_INSTRUCTION = (
    "- Include `user_message_ja` in the result JSON. Let the LLM write it as natural Japanese for the human operator; "
    "do not force headings or a checklist, and keep internal ids/status words out of the prose unless they are genuinely useful."
)
USER_MESSAGE_JA_FINAL_INSTRUCTION = (
    "- In the final answer before the required completion line, write the same `user_message_ja` naturally instead of an internal status dump."
)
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
AUTO_COMMIT_FORBIDDEN_PATH_TERMS = (
    ".env",
    ".runtime",
    "secret",
    "secrets",
    "token",
    "credential",
    "credentials",
    "private-key",
    "private_key",
)
AUTO_COMMIT_FORBIDDEN_PREFIXES = (
    "client/src/app/auth/",
    "client/src/shared/auth/",
    "container/db/",
    "container/payments/",
    "deploy/envs/",
    "deploy/ops/.runtime/",
    "deploy/providers/",
)
AUTO_COMMIT_DEPENDENCY_FILENAMES = {
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lockb",
    "requirements.txt",
    "requirements-dev.txt",
    "pyproject.toml",
    "poetry.lock",
    "uv.lock",
}
PACKAGE_JSON_SAFE_AUTOCOMMIT_KEYS = {"scripts"}
AUTO_COMMIT_SECRET_VALUE_PATTERNS = (
    re.compile(r"BEGIN (?:RSA |EC |OPENSSH |)?PRIVATE KEY"),
    re.compile(r"\bsk-(?:proj|svcacct|admin|user)?-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bsk_(?:live|test)_[A-Za-z0-9]{12,}"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}"),
)
AUTO_COMMIT_SENSITIVE_ENV_KEY_PATTERNS = (
    re.compile(r"\bAWS_SECRET_ACCESS_KEY\b"),
    re.compile(r"\bAUTH0_[A-Z0-9_]*SECRET\b"),
)
AUTO_COMMIT_INTENT_TEXT_LIMIT = 200_000
AUTO_COMMIT_INTENT_STOPWORDS = {
    "000",
    "2048",
    "add",
    "api",
    "app",
    "build",
    "client",
    "conf",
    "config",
    "container",
    "contract",
    "core",
    "data",
    "file",
    "from",
    "gen",
    "index",
    "init",
    "json",
    "main",
    "model",
    "models",
    "module",
    "page",
    "py",
    "route2048",
    "router",
    "routers",
    "schema",
    "schemas",
    "service",
    "services",
    "src",
    "style",
    "test",
    "tests",
    "tsx",
    "type",
    "types",
    "value",
    "yaml",
    "yml",
}
AUTO_COMMIT_STRONG_INTENT_TERMS = {
    "accounting",
    "agent",
    "alembic",
    "android",
    "artifact",
    "auth",
    "billing",
    "chat",
    "copilot",
    "deploy",
    "dispatch",
    "engine",
    "fly",
    "inventory",
    "ios",
    "llm",
    "migration",
    "native",
    "outbox",
    "payments",
    "plan",
    "project",
    "provider",
    "quota",
    "runtime",
    "search",
    "shared",
    "skill",
    "source",
    "staging",
    "sync",
    "tauri",
    "usage",
    "worker",
}
AUTO_COMMIT_BROAD_INTENT_TERMS = {"agent", "artifact", "deploy", "project", "provider", "runtime", "shared", "source", "sync"}
AUTO_COMMIT_NARROW_INTENT_TERMS = AUTO_COMMIT_STRONG_INTENT_TERMS - AUTO_COMMIT_BROAD_INTENT_TERMS
AUTO_COMMIT_CROSS_OWNER_SINGLE_INTENT_TERMS = {
    "auth",
    "billing",
    "copilot",
    "dispatch",
    "payments",
    "quota",
    "search",
    "tauri",
}
AUTO_COMMIT_COMPOUND_INTENT_PRIORITY = (
    "llm-accounting-outbox",
    "shared-engine",
    "native-shell",
    "deploy-inventory",
)
OPERATOR_DECISION_JUDGE_VERSION = "operator-decision-llm-v1"
OPERATOR_DECISION_JUDGE_TIMEOUT_SECONDS = 90
OPERATOR_DECISION_JUDGE_MAX_MESSAGES = 80
OPERATOR_DECISION_CONFIDENCE_MIN = 0.74
OPERATOR_DECISION_JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "action": {
            "type": "string",
            "enum": ["approve_package", "hold", "ask_clarification", "no_decision"],
        },
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "message_digest": {"type": "string"},
        "package_id": {"type": "string"},
        "reason_ja": {"type": "string"},
        "operator_message_summary_ja": {"type": "string"},
    },
    "required": [
        "action",
        "confidence",
        "message_digest",
        "package_id",
        "reason_ja",
        "operator_message_summary_ja",
    ],
}
SEMANTIC_WORKER_CLEANUP_VERSION = "semantic-worker-cleanup-v1"
SEMANTIC_WORKER_CLEANUP_TIMEOUT_SECONDS = 120
SEMANTIC_WORKER_CLEANUP_MAX_WORKERS = 12
MAX_RESULT_UPDATE_REQUESTS_PER_RUN = 6
SEMANTIC_WORKER_CLEANUP_CONFIDENCE_MIN = 0.82
SEMANTIC_WORKER_CLEANUP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "session_id": {"type": "string"},
                    "action": {
                        "type": "string",
                        "enum": [
                            "archive_complete",
                            "release_to_integration",
                            "request_result_update",
                            "keep_waiting",
                            "keep_working",
                            "unclear",
                        ],
                    },
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "reason_ja": {"type": "string"},
                    "evidence_ja": {"type": "string"},
                    "next_state_ja": {"type": "string"},
                },
                "required": [
                    "session_id",
                    "action",
                    "confidence",
                    "reason_ja",
                    "evidence_ja",
                    "next_state_ja",
                ],
            },
        }
    },
    "required": ["decisions"],
}
SEMANTIC_WORKER_COMPLETE_RESULT_STATUSES = {
    "discovery_no_findings",
    "staging_deployed",
    "stale_or_invalid",
}
SEMANTIC_WORKER_INTEGRATION_RESULT_STATUSES = {"fix_committed", "merge_resolved"}
SEMANTIC_WORKER_COMPLETE_QUEUE_STATUSES = {
    "close_candidate",
    "closed",
    "closed_by_cleanup",
    "closed_by_user",
    "completed",
    "deployed",
    "done",
}
SEMANTIC_WORKER_INTEGRATION_QUEUE_STATUSES = {"commit_ready"}
APPROVAL_PACKAGE_LABELS = {
    "client/native-shell": "Native shell generated resources",
    "client/app-routes": "Client app routes",
    "deploy/release-contract": "Deploy release contract",
    "deploy/shared-engine": "Deploy shared-engine env",
    "git/hygiene": "Git hygiene and generated files",
    "main/agent-runtime": "Agent runtime contract",
    "main/chat-artifacts": "Chat and artifact contract",
    "main/api-contracts": "Main API contracts",
    "main/llm-accounting-outbox": "LLM accounting outbox / quota accounting",
    "main/quota-usage": "Quota and usage contract",
    "payments/plan-billing": "Payments plan and billing",
    "release/staging": "Staging deploy",
}
APPROVAL_PACKAGE_LANE_BY_KEY = {
    "client/native-shell": "client-native-shell",
    "client/app-routes": "client-app-routes",
    "deploy/release-contract": "deploy-release-contract",
    "deploy/shared-engine": "deploy-release-contract",
    "git/hygiene": "git-hygiene",
    "main/agent-runtime": "main-agent-runtime",
    "main/chat-artifacts": "main-chat-artifacts",
    "main/api-contracts": "main-api-contracts",
    "main/llm-accounting-outbox": "main-quota-usage",
    "main/quota-usage": "main-quota-usage",
    "payments/plan-billing": "payments-plan-billing",
    "release/staging": "release-staging",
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


def result_path_replacement_roots() -> list[Path]:
    """Return known absolute roots that can be safely rewritten in worker results."""

    roots = [PRODUCT_ROOT, CANONICAL_PRODUCT_ROOT, CONTROL_ROOT, AUTOMATION_ROOT, WORKSPACE_ROOT]
    unique: dict[str, Path] = {}
    for root in roots:
        unique[str(root)] = root
    return sorted(unique.values(), key=lambda path: len(str(path)), reverse=True)


def known_absolute_path_replacements() -> list[tuple[str, str]]:
    """Return absolute path replacement pairs for worker result text."""

    pairs: list[tuple[str, str]] = []
    for root in result_path_replacement_roots():
        root_text = str(root)
        relative = workspace_relative(root)
        if relative == ".":
            pairs.extend(
                [
                    (f"file://{root_text}/", ""),
                    (f"{root_text}/", ""),
                    (f"file://{root_text}", "."),
                    (root_text, "."),
                ]
            )
        else:
            pairs.extend(
                [
                    (f"file://{root_text}/", f"{relative}/"),
                    (f"{root_text}/", f"{relative}/"),
                    (f"file://{root_text}", relative),
                    (root_text, relative),
                ]
            )
    return pairs


ABSOLUTE_FILESYSTEM_PATH_RE = re.compile(
    r"(?<![\w.:/-])(?:file://)?/(?:Users|private|var|tmp|opt|etc|Volumes|app)/[^\s`'\"),\]}]+"
)
FILE_URI_RE = re.compile(r"file://[^\s`'\"),\]}]+")


def sanitize_worker_result_text(value: str, *, redact_unknown_absolute: bool) -> str:
    """Rewrite unsafe local path text from worker result evidence."""

    text = value
    for before, after in known_absolute_path_replacements():
        text = text.replace(before, after)
    if redact_unknown_absolute:
        text = ABSOLUTE_FILESYSTEM_PATH_RE.sub("<absolute-path-redacted>", text)
        text = FILE_URI_RE.sub("<file-uri-redacted>", text)
    return text


def runtime_report_reference_path() -> Path:
    """Return the stable state file used when Markdown runtime reports are retired."""

    return STATE_PATH


def runtime_reference_line(report: Path) -> str:
    """Return the operator-facing reference line for notifications."""

    if not RUNTIME_REPORTS_ENABLED and report == runtime_report_reference_path():
        return f"State: {RUNTIME_STATE_REFERENCE}"
    return f"Report: {workspace_relative(report)}"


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


def parse_iso_timestamp(value: Any) -> dt.datetime | None:
    """Parse an ISO timestamp into an aware datetime when possible."""

    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.datetime.now().astimezone().tzinfo)
    return parsed


def timestamp_age_hours(value: Any) -> float | None:
    """Return the age of an ISO timestamp in local hours."""

    parsed = parse_iso_timestamp(value)
    if not parsed:
        return None
    return max(0.0, (dt.datetime.now().astimezone() - parsed.astimezone()).total_seconds() / 3600)


class ProgressRecorder:
    """Emit optional JSONL progress without contaminating the final stdout JSON."""

    def __init__(self, *, enabled: bool, command: str) -> None:
        self.enabled = enabled
        self.command = command
        self.started_monotonic = time.monotonic()
        self.sequence = 0
        self.timings: list[dict[str, Any]] = []

    def emit(self, phase: str, status: str, **fields: Any) -> None:
        """Write one progress event to stderr when progress output is enabled."""

        if not self.enabled:
            return
        self.sequence += 1
        event = {
            "event": "control_plane_progress",
            "command": self.command,
            "phase": phase,
            "seq": self.sequence,
            "status": status,
            "timestamp": now_iso(),
            **fields,
        }
        print(json.dumps(event, ensure_ascii=False, sort_keys=True), file=sys.stderr, flush=True)

    def start(self, phase: str, **fields: Any) -> dict[str, Any]:
        """Record and optionally emit the start of a control-plane phase."""

        token = {"phase": phase, "started_monotonic": time.monotonic(), "fields": fields}
        self.emit(phase, "start", **fields)
        return token

    def end(self, token: dict[str, Any], status: str = "done", **fields: Any) -> None:
        """Record and optionally emit the end of a control-plane phase."""

        duration_ms = int((time.monotonic() - float(token["started_monotonic"])) * 1000)
        timing = {
            "phase": str(token["phase"]),
            "status": status,
            "duration_ms": duration_ms,
            **fields,
        }
        self.timings.append(timing)
        self.emit(str(token["phase"]), status, duration_ms=duration_ms, **fields)

    def fail(self, token: dict[str, Any], error: BaseException) -> None:
        """Record and optionally emit a failed phase."""

        self.end(token, "failed", error=str(error)[-1000:])

    def summary(self) -> dict[str, Any]:
        """Return compact run timing data for the operator JSON."""

        return {
            "enabled": self.enabled,
            "total_duration_ms": int((time.monotonic() - self.started_monotonic) * 1000),
            "phases": self.timings,
        }


def compact_digest(value: str) -> str:
    """Return a short stable digest for registry audit fields."""

    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def codex_config_network_policy(sandbox: str, *, network_access_override: bool = False) -> dict[str, Any]:
    """Inspect the local Codex config that controls worker sandbox networking."""

    config_path = CODEX_HOME / "config.toml"
    payload: dict[str, Any] = {
        "config_path": str(config_path),
        "sandbox": sandbox,
        "workspace_write_network_access_override": bool(network_access_override),
        "workspace_write_network_access": None,
        "ok": True,
    }
    if sandbox != "workspace-write":
        payload["note"] = "workspace-write network policy is not required for this sandbox"
        return payload
    if network_access_override:
        payload["workspace_write_network_access"] = True
        payload["source"] = "worker_argv_override"
        payload["override"] = WORKER_NETWORK_CONFIG_OVERRIDE
        return payload
    if not config_path.is_file():
        payload["ok"] = False
        payload["error"] = "Codex config.toml is missing"
        return payload
    try:
        config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        payload["ok"] = False
        payload["error"] = f"Codex config.toml parse error: {exc}"
        return payload
    workspace_write = config.get("sandbox_workspace_write", {})
    enabled = bool(workspace_write.get("network_access"))
    payload["workspace_write_network_access"] = enabled
    if not enabled:
        payload["ok"] = False
        payload["error"] = "sandbox_workspace_write.network_access is not true"
    return payload


def worker_network_preflight_required(owner_area: str, worker_lane: str, allow_staging_release: bool) -> bool:
    """Return whether this worker must have provider network access before dispatch."""

    return bool(
        allow_staging_release
        or owner_area in {"deploy", RELEASE_OWNER_AREA}
        or worker_lane in {"deploy-release-contract", "release-staging"}
    )


def redacted_stderr_tail(value: str, *, limit: int = 800) -> str:
    """Return a compact stderr tail without obvious credential-looking tokens."""

    text = value.strip()
    text = re.sub(r"AKIA[0-9A-Z]{16}", "<redacted-access-key>", text)
    text = re.sub(r"(?i)(aws_secret_access_key|secret_access_key)\s*=\s*\S+", r"\1=<redacted>", text)
    text = re.sub(r"(?i)(token|secret|password)=\S+", r"\1=<redacted>", text)
    return text[-limit:]


def network_command_check(name: str, argv: list[str], *, env: dict[str, str], timeout_seconds: int = 20) -> dict[str, Any]:
    """Run a short read-only network command and return sanitized evidence."""

    try:
        completed = subprocess.run(
            argv,
            cwd=WORKSPACE_ROOT,
            env=env,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"name": name, "ok": False, "error": f"timeout after {timeout_seconds}s"}
    return {
        "name": name,
        "ok": completed.returncode == 0,
        "exit_code": completed.returncode,
        **({"stderr_tail": redacted_stderr_tail(completed.stderr)} if completed.returncode else {}),
    }


def worker_host_network_preflight(
    *,
    sandbox: str,
    owner_area: str,
    worker_lane: str,
    allow_staging_release: bool,
    network_access_override: bool = False,
) -> dict[str, Any]:
    """Check host and Codex config prerequisites before dispatching a network-dependent worker."""

    required = worker_network_preflight_required(owner_area, worker_lane, allow_staging_release)
    payload: dict[str, Any] = {
        "checked_at": now_iso(),
        "required": required,
        "sandbox": sandbox,
        "owner_area": owner_area,
        "worker_lane": worker_lane,
        "ok": True,
        "config": codex_config_network_policy(sandbox, network_access_override=network_access_override),
        "dns": [],
        "aws": [],
        "errors": [],
    }
    if not payload["config"].get("ok", False):
        payload["ok"] = False
        payload["errors"].append(payload["config"].get("error", "Codex network policy is not ready"))

    for host in WORKER_NETWORK_DNS_HOSTS:
        try:
            socket.getaddrinfo(host, 443)
            payload["dns"].append({"host": host, "ok": True})
        except OSError as exc:
            payload["ok"] = False
            payload["dns"].append({"host": host, "ok": False, "error": str(exc)})
            payload["errors"].append(f"DNS failed for {host}: {exc}")

    if required:
        aws_path = shutil.which("aws")
        if not aws_path:
            payload["ok"] = False
            payload["errors"].append("aws CLI is not available")
        else:
            env = os.environ.copy()
            env.update({"AWS_REGION": WORKER_NETWORK_AWS_REGION, "AWS_DEFAULT_REGION": WORKER_NETWORK_AWS_REGION})
            payload["aws"].extend(
                [
                    network_command_check("aws-sts", [aws_path, "sts", "get-caller-identity"], env=env),
                    network_command_check(
                        "aws-s3-head-bucket",
                        [aws_path, "s3api", "head-bucket", "--bucket", WORKER_NETWORK_S3_BUCKET, "--region", WORKER_NETWORK_AWS_REGION],
                        env=env,
                    ),
                    network_command_check(
                        "aws-s3-head-object",
                        [
                            aws_path,
                            "s3api",
                            "head-object",
                            "--bucket",
                            WORKER_NETWORK_S3_BUCKET,
                            "--key",
                            WORKER_NETWORK_S3_STATE_KEY,
                            "--region",
                            WORKER_NETWORK_AWS_REGION,
                        ],
                        env=env,
                    ),
                ]
            )
            for check in payload["aws"]:
                if not check.get("ok", False):
                    payload["ok"] = False
                    payload["errors"].append(f"{check['name']} failed")
    return payload


def worker_network_preflight_prompt() -> str:
    """Return worker prompt text that makes in-worker network failures explicit."""

    return "\n".join(
        [
            "Worker startup network preflight:",
            "- If this task uses internet/provider access, first verify from inside this worker that DNS/network access is available.",
            f"- For deploy/release/AWS tasks, verify DNS for `{WORKER_NETWORK_DNS_HOSTS[0]}` and `{WORKER_NETWORK_DNS_HOSTS[1]}`, then run read-only AWS checks for STS, S3 head-bucket, and S3 head-object. Do not print AWS account ids, credentials, tokens, or secret values.",
            "- If the preflight fails, stop before network-dependent work. Write the normal result JSON when the workorder has one, set needs_user true and next_action ask_user, and describe the failed preflight in natural Japanese.",
            "- When you write a result JSON for a network-dependent task, include a compact `network_preflight` object with ok/fail booleans.",
        ]
    )


def compact_display_fragment(value: str, *, limit: int = 48) -> str:
    """Return a short readable fragment for worker display names."""

    text = re.sub(r"\s+", " ", value.replace("`", "")).strip()
    if not text:
        return "manual task"
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def lane_by_id(lane_id: str) -> dict[str, Any] | None:
    """Return a configured worker lane by id."""

    return WORKER_LANES_BY_ID.get(str(lane_id or "").strip())


def default_worker_lane(owner_area: str) -> str:
    """Return the default lane for an owner area."""

    owner = normalized_owner_area(owner_area) if owner_area else "unknown"
    return DEFAULT_WORKER_LANE_BY_OWNER.get(owner, owner)


def validate_worker_lane(owner_area: str, lane_id: str) -> dict[str, Any]:
    """Validate that a lane is known and belongs to the requested owner area."""

    owner = normalized_owner_area(owner_area)
    lane = lane_by_id(lane_id)
    if not lane:
        raise SystemExit(f"unknown worker lane `{lane_id}`")
    if lane.get("owner_area") != owner:
        raise SystemExit(f"worker lane `{lane_id}` belongs to `{lane.get('owner_area')}`, not `{owner}`")
    return lane


def item_search_text(item: dict[str, Any]) -> str:
    """Return text used to infer a worker lane from a queue/proposal item."""

    values: list[str] = []
    for key in ("id", "title", "summary", "source_path", "owner_area", "dispatch_owner_area"):
        value = item.get(key)
        if value:
            values.append(str(value))
    for key in ("paths", "focus", "known_problem_titles"):
        value = item.get(key)
        if isinstance(value, list):
            values.extend(str(entry) for entry in value)
    return " ".join(values).lower()


def item_paths(item: dict[str, Any]) -> list[str]:
    """Return product-ish paths carried by a queue/proposal item."""

    paths: list[str] = []
    for key in ("paths", "changed_files"):
        value = item.get(key)
        if isinstance(value, list):
            paths.extend(str(entry) for entry in value if entry)
    for key in ("source_path", "result_path", "workorder_path"):
        value = item.get(key)
        if value:
            paths.append(str(value))
    return paths


def path_is_under(path: str, prefix: str) -> bool:
    """Return whether a workspace-relative path is inside a configured prefix."""

    normalized_path = path.strip().lstrip("./")
    normalized_prefix = prefix.strip().lstrip("./")
    return normalized_path == normalized_prefix or normalized_path.startswith(f"{normalized_prefix}/")


def lane_match_score(lane: dict[str, Any], item: dict[str, Any]) -> int:
    """Score how well a lane matches a queue/proposal item."""

    score = 0
    paths = item_paths(item)
    for path in paths:
        for prefix in lane.get("paths", []):
            if path_is_under(path, str(prefix)):
                score += 50 + len(str(prefix))
    text = item_search_text(item)
    for keyword in lane.get("keywords", []):
        if str(keyword).lower() in text:
            score += 3
    return score


def select_worker_lane(owner_area: str, item: dict[str, Any] | None = None) -> dict[str, Any]:
    """Select a validated lane for a queue/proposal item."""

    item = item or {}
    owner = normalized_owner_area(owner_area)
    explicit = str(item.get("dispatch_worker_lane") or item.get("worker_lane") or item.get("lane") or "").strip()
    if explicit:
        return validate_worker_lane(owner, explicit)

    owner_lanes = [lane for lane in WORKER_LANES if lane.get("owner_area") == owner]
    if item and owner_lanes:
        scored = [(lane_match_score(lane, item), lane) for lane in owner_lanes]
        scored.sort(key=lambda pair: (-pair[0], str(pair[1]["id"])))
        if scored and scored[0][0] > 0:
            return scored[0][1]

    return validate_worker_lane(owner, default_worker_lane(owner))


def enrich_item_worker_routing(item: dict[str, Any]) -> dict[str, Any]:
    """Attach owner-area lane routing fields to a queue item."""

    owner_area = normalized_owner_area(str(item.get("dispatch_owner_area") or item.get("owner_area") or "unknown"))
    lane = select_worker_lane(owner_area, item)
    item["dispatch_owner_area"] = owner_area
    item["dispatch_worker_lane"] = str(lane["id"])
    item["conflict_key"] = str(lane.get("conflict_key") or lane["id"])
    item["lane_label"] = str(lane.get("label") or lane["id"])
    if not item.get("allowed_paths"):
        item["allowed_paths"] = list(lane.get("paths") or [])
    return item


def item_routing_key(item: dict[str, Any]) -> str:
    """Return the conflict key used for worker reuse and exclusion."""

    return str(item.get("conflict_key") or item.get("dispatch_worker_lane") or item.get("dispatch_owner_area") or item.get("owner_area") or "unknown")


def worker_routing_key(worker: dict[str, Any]) -> str:
    """Return the conflict key used for a worker registry entry."""

    return str(worker.get("conflict_key") or worker.get("worker_lane") or worker.get("owner_area") or "unknown")


def validate_worker_lane_catalog() -> list[str]:
    """Return lane catalog validation errors."""

    errors: list[str] = []
    seen_ids: set[str] = set()
    seen_conflict_keys: set[str] = set()
    for lane in WORKER_LANES:
        lane_id = str(lane.get("id") or "")
        owner_area = str(lane.get("owner_area") or "")
        conflict_key = str(lane.get("conflict_key") or "")
        if not lane_id:
            errors.append("worker lane missing id")
        if lane_id in seen_ids:
            errors.append(f"duplicate worker lane id: {lane_id}")
        seen_ids.add(lane_id)
        if not owner_area:
            errors.append(f"worker lane {lane_id} missing owner_area")
        if not conflict_key:
            errors.append(f"worker lane {lane_id} missing conflict_key")
        if conflict_key in seen_conflict_keys:
            errors.append(f"duplicate worker lane conflict_key: {conflict_key}")
        seen_conflict_keys.add(conflict_key)
        if not lane.get("paths"):
            errors.append(f"worker lane {lane_id} missing paths")
    for owner_area, lane_id in DEFAULT_WORKER_LANE_BY_OWNER.items():
        lane = WORKER_LANES_BY_ID.get(lane_id)
        if not lane:
            errors.append(f"default lane for {owner_area} is unknown: {lane_id}")
        elif lane.get("owner_area") != owner_area:
            errors.append(f"default lane {lane_id} does not belong to {owner_area}")
    return errors


def display_name_for_owner(owner_area: str, title: str = "") -> str:
    """Return a stable human-readable worker display name."""

    owner = compact_display_fragment(owner_area, limit=24)
    fragment = compact_display_fragment(title, limit=48)
    if title:
        return f"route2048 / worker: {owner} / {fragment}"
    return f"route2048 / worker: {owner}"


def display_name_for_item(item: dict[str, Any]) -> str:
    """Return the display name for a queue item or workorder."""

    owner_area = str(item.get("dispatch_worker_lane") or item.get("dispatch_owner_area") or item.get("owner_area") or "unknown")
    title = str(item.get("title") or item.get("id") or "")
    return display_name_for_owner(owner_area, title)


def run_timestamp() -> str:
    """Return a compact local timestamp for report filenames."""

    return dt.datetime.now().astimezone().strftime("%H%M%S%f")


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


def find_active_worker(workers: dict[str, Any], owner_area: str, *, conflict_key: str | None = None) -> dict[str, Any] | None:
    """Find an active worker for an owner area and lane conflict key."""

    expected_key = conflict_key or default_worker_lane(owner_area)
    for worker in workers["workers"]:
        if (
            worker.get("status") == "active"
            and worker.get("owner_area") == owner_area
            and worker_routing_key(worker) == expected_key
            and worker_session_id(worker)
        ):
            return worker
    return None


def find_worker_by_session(workers: dict[str, Any], session_id: str) -> dict[str, Any] | None:
    """Find a worker by session id."""

    for worker in workers["workers"]:
        if worker_session_id(worker) == session_id:
            return worker
    return None


def find_worker_dispatch_by_workorder(workers: dict[str, Any], workorder_id: str) -> tuple[dict[str, Any], dict[str, Any]] | tuple[None, None]:
    """Find the worker and dispatch record for a workorder id."""

    for worker in workers.get("workers", []):
        for dispatch in worker.get("dispatches", []):
            if dispatch.get("workorder_id") == workorder_id:
                return worker, dispatch
    return None, None


def worker_has_running_dispatch(worker: dict[str, Any]) -> bool:
    """Return whether the worker still has a runner marked as running."""

    return any(dispatch.get("runner_status") == "running" for dispatch in worker.get("dispatches", []))


def clear_worker_waiting_state(worker: dict[str, Any]) -> None:
    """Clear workorder-scoped waiting metadata from a worker."""

    for key in (
        "waiting_since",
        "waiting_workorder_id",
        "waiting_reason",
        "waiting_queue_status",
        "waiting_next_action",
        "waiting_result_status",
    ):
        worker.pop(key, None)


def worker_is_retired(worker: dict[str, Any]) -> bool:
    """Return whether a worker has been explicitly retired."""

    return str(worker.get("status") or "").startswith("retired") or bool(worker.get("retired_at"))


def worker_is_release_staging_record(worker: dict[str, Any]) -> bool:
    """Return whether a worker registry record belongs to the staging release lane."""

    if worker.get("worker_lane") == "release-staging":
        return True
    if str(worker.get("last_workorder_id") or "").startswith("release-staging-"):
        return True
    return any(
        str(dispatch.get("workorder_id") or "").startswith("release-staging-")
        for dispatch in worker.get("dispatches", [])
        if isinstance(dispatch, dict)
    )


def worker_has_only_completed_dispatches(worker: dict[str, Any]) -> bool:
    """Return whether every recorded runner dispatch is terminal and completed."""

    dispatches = [dispatch for dispatch in worker.get("dispatches", []) if isinstance(dispatch, dict)]
    if not dispatches:
        return False
    return all(str(dispatch.get("runner_status") or "") == "completed" for dispatch in dispatches)


def mark_worker_waiting_for_user(
    worker: dict[str, Any],
    *,
    workorder_id: str,
    item: dict[str, Any],
    synced_at: str,
) -> bool:
    """Mark a worker as reserved for a workorder awaiting human input."""

    before = json.dumps(worker, ensure_ascii=False, sort_keys=True)
    if worker.get("waiting_workorder_id") != workorder_id:
        worker["waiting_since"] = synced_at
    else:
        worker.setdefault("waiting_since", synced_at)
    worker["status"] = WORKER_WAITING_STATUS
    worker["waiting_workorder_id"] = workorder_id
    worker["waiting_reason"] = str(item.get("result_user_message_ja") or item.get("result_summary") or "").strip()
    worker["waiting_queue_status"] = str(item.get("status") or "")
    worker["waiting_next_action"] = str(item.get("next_action") or "")
    worker["waiting_result_status"] = str(item.get("result_status") or "")
    return before != json.dumps(worker, ensure_ascii=False, sort_keys=True)


def release_worker_from_waiting_if_resolved(worker: dict[str, Any], workorder_id: str) -> bool:
    """Return a waiting worker to active once its workorder no longer needs the user."""

    if worker.get("status") != WORKER_WAITING_STATUS:
        return False
    if worker.get("waiting_workorder_id") and worker.get("waiting_workorder_id") != workorder_id:
        return False
    before = json.dumps(worker, ensure_ascii=False, sort_keys=True)
    clear_worker_waiting_state(worker)
    if not worker_has_running_dispatch(worker):
        worker["status"] = "active"
    return before != json.dumps(worker, ensure_ascii=False, sort_keys=True)


def reconcile_worker_waiting_state(queue: list[dict[str, Any]], workers: dict[str, Any]) -> bool:
    """Keep worker waiting status aligned with queue items that need human input."""

    changed = False
    queue_by_id = {str(item.get("id")): item for item in queue if item.get("id")}
    for item in queue:
        workorder_id = str(item.get("id") or "")
        if not workorder_id or item.get("status") != "needs_user":
            continue
        worker, _dispatch = find_worker_dispatch_by_workorder(workers, workorder_id)
        if worker and not worker_is_retired(worker) and worker.get("last_workorder_id") == workorder_id:
            synced_at = str(item.get("result_synced_at") or item.get("updated_at") or now_iso())
            changed = mark_worker_waiting_for_user(worker, workorder_id=workorder_id, item=item, synced_at=synced_at) or changed

    for worker in workers.get("workers", []):
        if worker.get("status") != WORKER_WAITING_STATUS:
            continue
        workorder_id = str(worker.get("waiting_workorder_id") or worker.get("last_workorder_id") or "")
        if worker_is_retired(worker):
            before = json.dumps(worker, ensure_ascii=False, sort_keys=True)
            clear_worker_waiting_state(worker)
            worker["status"] = "retired"
            changed = before != json.dumps(worker, ensure_ascii=False, sort_keys=True) or changed
            continue
        if worker.get("last_workorder_id") != workorder_id:
            changed = release_worker_from_waiting_if_resolved(worker, workorder_id) or changed
            continue
        item = queue_by_id.get(workorder_id)
        if not item or item.get("status") != "needs_user":
            changed = release_worker_from_waiting_if_resolved(worker, workorder_id) or changed
    return changed


def retire_sessionless_completed_release_workers(queue: list[dict[str, Any]], workers: dict[str, Any]) -> bool:
    """Retire completed release-runner registry records that never produced an App thread id."""

    queue_by_id = queue_item_by_id(queue)
    changed = False
    retired_at = now_iso()
    for worker in workers.get("workers", []):
        if worker_session_id(worker) or worker_is_retired(worker):
            continue
        if not worker_is_release_staging_record(worker):
            continue
        if worker.get("current_run_id") or worker.get("current_workorder_id") or worker_has_running_dispatch(worker):
            continue
        if not worker_has_only_completed_dispatches(worker):
            continue
        workorder_ids = [
            str(dispatch.get("workorder_id") or "")
            for dispatch in worker.get("dispatches", [])
            if isinstance(dispatch, dict) and str(dispatch.get("workorder_id") or "").startswith("release-staging-")
        ]
        if not workorder_ids:
            continue
        queue_items = [queue_by_id.get(workorder_id) for workorder_id in workorder_ids]
        if not all(item and item.get("status") in CLOSED_QUEUE_STATUSES for item in queue_items):
            continue
        before = json.dumps(worker, ensure_ascii=False, sort_keys=True)
        clear_worker_waiting_state(worker)
        for key in ("current_run_id", "current_workorder_id", "runner_pid"):
            worker.pop(key, None)
        worker["status"] = "retired_after_queue_closed"
        worker["retired_at"] = retired_at
        worker["retired_by"] = "worker_registry_cleanup"
        worker["retired_reason"] = "sessionless release-staging runner record has only completed dispatches and closed queue items"
        worker["thread_archive_reason"] = "no Codex App session id was recorded for this detached runner"
        changed = before != json.dumps(worker, ensure_ascii=False, sort_keys=True) or changed
    return changed


def pid_is_running(pid: Any) -> bool:
    """Return whether a local process id is still alive."""

    try:
        process_id = int(pid)
    except (TypeError, ValueError):
        return False
    if process_id <= 0:
        return False
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def terminate_worker_runner_process(pid: Any) -> dict[str, Any]:
    """Terminate a detached worker runner after a valid workorder result is present."""

    try:
        process_id = int(pid)
    except (TypeError, ValueError):
        return {"ok": False, "pid": pid, "reason": "invalid_pid"}
    if process_id <= 0:
        return {"ok": False, "pid": process_id, "reason": "invalid_pid"}
    if not pid_is_running(process_id):
        return {"ok": True, "pid": process_id, "terminated": False, "reason": "already_exited"}
    try:
        os.killpg(os.getpgid(process_id), signal.SIGTERM)
    except ProcessLookupError:
        return {"ok": True, "pid": process_id, "terminated": False, "reason": "already_exited"}
    except PermissionError as exc:
        return {"ok": False, "pid": process_id, "terminated": False, "reason": f"permission_denied: {exc}"}
    except OSError as exc:
        return {"ok": False, "pid": process_id, "terminated": False, "reason": str(exc)}
    return {"ok": True, "pid": process_id, "terminated": True, "signal": "SIGTERM"}


def valid_workorder_result_for_dispatch(dispatch: dict[str, Any]) -> tuple[Path, dict[str, Any]] | None:
    """Return a valid deterministic workorder result for a running dispatch, if present."""

    workorder_id = str(dispatch.get("workorder_id") or "").strip()
    if not workorder_id:
        return None
    path = result_path_for_workorder_id(workorder_id)
    if not path.exists():
        return None
    try:
        result = normalize_worker_result(read_json(path), expected_workorder_id=workorder_id)
    except (OSError, json.JSONDecodeError, SystemExit):
        return None
    return path, result


def runner_result_path_for_dispatch(dispatch: dict[str, Any]) -> Path | None:
    """Return the detached runner result path for a dispatch when one is recorded."""

    path_value = str(dispatch.get("runner_result_path") or "").strip()
    if not path_value:
        return None
    return resolve_control_path(path_value)


def runner_result_for_dispatch(dispatch: dict[str, Any]) -> dict[str, Any]:
    """Read a detached runner result for a dispatch when it exists."""

    result_path = runner_result_path_for_dispatch(dispatch)
    if not result_path or not result_path.exists():
        return {}
    try:
        result = read_json(result_path)
    except (OSError, json.JSONDecodeError):
        return {}
    return result if isinstance(result, dict) else {}


def runner_session_id_for_dispatch(dispatch: dict[str, Any]) -> str:
    """Return the Codex session id captured by the detached runner."""

    return str(runner_result_for_dispatch(dispatch).get("session_id") or "").strip()


def backfill_worker_sessions_from_runner_results(workers: dict[str, Any]) -> bool:
    """Copy session ids from detached runner results into dispatch and worker records."""

    changed = False
    for worker in workers.get("workers", []):
        if not isinstance(worker, dict):
            continue
        for dispatch in worker.get("dispatches", []):
            if not isinstance(dispatch, dict):
                continue
            session_id = str(dispatch.get("session_id") or "").strip() or runner_session_id_for_dispatch(dispatch)
            if not session_id:
                continue
            if dispatch.get("session_id") != session_id:
                dispatch["session_id"] = session_id
                changed = True
            if not worker.get("session_id"):
                worker["session_id"] = session_id
                changed = True
            if worker.get("status") == WORKER_STATUS_RESULT_ONLY_COMPLETED and not worker_is_retired(worker):
                worker["status"] = "active"
                changed = True
            runner_result = runner_result_for_dispatch(dispatch)
            if runner_result.get("thread_registration") and dispatch.get("thread_registration") != runner_result["thread_registration"]:
                dispatch["thread_registration"] = runner_result["thread_registration"]
                changed = True
    return changed


def backfill_result_session_id_from_worker(result: dict[str, Any], workers: dict[str, Any]) -> dict[str, Any]:
    """Return a result with a missing session id filled from its worker runner state."""

    if result.get("session_id"):
        return result
    worker, dispatch = find_worker_dispatch_by_workorder(workers, str(result.get("workorder_id") or ""))
    if not worker or not dispatch:
        return result
    session_id = str(dispatch.get("session_id") or "").strip() or str(worker.get("session_id") or "").strip()
    if not session_id:
        session_id = runner_session_id_for_dispatch(dispatch)
    if not session_id:
        return result
    backfilled = dict(result)
    backfilled["session_id"] = session_id
    return backfilled


def mark_dispatch_completed_from_workorder_result(
    worker: dict[str, Any],
    dispatch: dict[str, Any],
    result_path: Path,
    result: dict[str, Any],
) -> dict[str, Any]:
    """Mark a runner complete when the worker wrote the authoritative result JSON."""

    timestamp = now_iso()
    result_session_id = str(result.get("session_id") or "").strip() or runner_session_id_for_dispatch(dispatch)
    if result_session_id and not result.get("session_id"):
        result = dict(result)
        result["session_id"] = result_session_id
    known_session_id = result_session_id or str(dispatch.get("session_id") or worker.get("session_id") or "")
    digest = result_digest(result)
    dispatch["runner_status"] = "completed"
    dispatch["runner_finished_at"] = timestamp
    dispatch["worker_start_state"] = WORKER_START_COMPLETED if known_session_id else WORKER_START_RESULT_ONLY_COMPLETED
    dispatch["runner_completed_from"] = "workorder_result"
    dispatch["workorder_result_path"] = workspace_relative(result_path)
    dispatch["workorder_result_digest"] = digest
    dispatch["result_path"] = workspace_relative(result_path)
    dispatch["result_digest"] = digest
    dispatch["result_status"] = result["status"]
    if result_session_id:
        dispatch["session_id"] = result_session_id
        worker["session_id"] = result_session_id
    termination = terminate_worker_runner_process(dispatch.get("runner_pid"))
    dispatch["runner_termination"] = termination
    if worker.get("current_run_id") == dispatch.get("runner_run_id"):
        worker.pop("current_run_id", None)
        worker.pop("current_workorder_id", None)
        worker.pop("runner_pid", None)
    worker["last_result_digest"] = digest
    worker["last_result_path"] = workspace_relative(result_path)
    worker["last_result_status"] = result["status"]
    worker["last_result_workorder_id"] = result["workorder_id"]
    worker["last_result_observed_at"] = timestamp
    worker["status"] = "active" if known_session_id else WORKER_STATUS_RESULT_ONLY_COMPLETED
    return {
        "ok": True,
        "owner_area": worker.get("owner_area", ""),
        "worker_lane": worker.get("worker_lane", ""),
        "conflict_key": worker.get("conflict_key", ""),
        "session_id": worker.get("session_id", ""),
        "status": "completed",
        "workorder_id": dispatch.get("workorder_id", ""),
        "completed_from": "workorder_result",
        "result_path": workspace_relative(result_path),
        "runner_termination": termination,
    }


def refresh_worker_runs() -> dict[str, Any]:
    """Refresh worker registry status from detached runner result files."""

    workers = load_workers()
    refreshed: list[dict[str, Any]] = []
    changed = backfill_worker_sessions_from_runner_results(workers)
    for worker in workers.get("workers", []):
        worker_has_running_dispatch = False
        for dispatch in worker.get("dispatches", []):
            if dispatch.get("runner_status") != "running":
                continue
            worker_has_running_dispatch = True
            workorder_result = valid_workorder_result_for_dispatch(dispatch)
            if workorder_result:
                result_path, result = workorder_result
                refreshed.append(mark_dispatch_completed_from_workorder_result(worker, dispatch, result_path, result))
                changed = True
                continue
            result_path_value = dispatch.get("runner_result_path")
            result_path = resolve_control_path(str(result_path_value)) if result_path_value else None
            if result_path and result_path.exists():
                result = read_json(result_path)
                if not isinstance(result, dict):
                    raise SystemExit(f"worker runner result must be a JSON object: {workspace_relative(result_path)}")
                status = "completed" if result.get("ok") else "failed"
                result_session_id = str(result.get("session_id") or "")
                known_session_id = result_session_id or str(dispatch.get("session_id") or worker.get("session_id") or "")
                dispatch["runner_status"] = status
                if result.get("ok"):
                    dispatch["worker_start_state"] = WORKER_START_COMPLETED if known_session_id else WORKER_START_RESULT_ONLY_COMPLETED
                else:
                    dispatch["worker_start_state"] = str(result.get("failure_phase") or "")
                dispatch["runner_finished_at"] = result.get("finished_at", now_iso())
                dispatch["runner_exit_code"] = result.get("exit_code")
                dispatch["duration_seconds"] = result.get("duration_seconds")
                dispatch["output_bytes"] = result.get("output_bytes")
                if result_session_id:
                    dispatch["session_id"] = result_session_id
                    worker["session_id"] = result_session_id
                if result.get("worker_lane"):
                    dispatch["worker_lane"] = result["worker_lane"]
                    worker["worker_lane"] = result["worker_lane"]
                if result.get("conflict_key"):
                    dispatch["conflict_key"] = result["conflict_key"]
                    worker["conflict_key"] = result["conflict_key"]
                if result.get("thread_registration"):
                    dispatch["thread_registration"] = result["thread_registration"]
                if result.get("error"):
                    dispatch["runner_error"] = result["error"]
                    dispatch["runner_failure_phase"] = result.get("failure_phase") or classify_worker_runner_failure(
                        str(result["error"]),
                        str(result.get("session_id") or worker.get("session_id") or ""),
                    )
                if worker.get("current_run_id") == dispatch.get("runner_run_id"):
                    worker.pop("current_run_id", None)
                    worker.pop("current_workorder_id", None)
                    worker.pop("runner_pid", None)
                worker["status"] = (
                    "active"
                    if result.get("ok") and known_session_id
                    else WORKER_STATUS_RESULT_ONLY_COMPLETED
                    if result.get("ok")
                    else "needs_attention"
                )
                refreshed.append(
                    {
                        "ok": bool(result.get("ok")),
                        "owner_area": worker.get("owner_area", ""),
                        "worker_lane": worker.get("worker_lane", ""),
                        "conflict_key": worker.get("conflict_key", ""),
                        "session_id": worker.get("session_id", ""),
                        "status": status,
                        "workorder_id": dispatch.get("workorder_id", ""),
                    }
                )
                changed = True
                continue
            if not pid_is_running(dispatch.get("runner_pid")):
                dispatch["runner_status"] = "lost"
                dispatch["worker_start_state"] = "runner_lost_before_result"
                dispatch["runner_finished_at"] = now_iso()
                dispatch["runner_error"] = "runner process is not alive and no result file was written"
                dispatch["runner_failure_phase"] = "runner_lost_before_result"
                worker["status"] = "needs_attention"
                refreshed.append(
                    {
                        "ok": False,
                        "owner_area": worker.get("owner_area", ""),
                        "worker_lane": worker.get("worker_lane", ""),
                        "conflict_key": worker.get("conflict_key", ""),
                        "session_id": worker.get("session_id", ""),
                        "status": "lost",
                        "workorder_id": dispatch.get("workorder_id", ""),
                    }
                )
                changed = True
        if worker.get("status") == "running" and not worker_has_running_dispatch:
            worker["status"] = "active"
            changed = True
    changed = normalize_worker_registry_records(workers, read_queue()) or changed
    if changed:
        write_json(WORKERS_PATH, workers)
    return {"mutated": changed, "refreshed": refreshed, "workers": workers}


def worker_runtime_truth_summary(workers: dict[str, Any]) -> dict[str, Any]:
    """Return worker counts that separate live runner processes from reusable threads."""

    reusable_worker_threads = 0
    running_worker_processes = 0
    running_workers_without_session = 0
    stale_running_workers = 0
    needs_attention_workers = 0
    result_only_workers = 0
    waiting_workers = 0
    for worker in workers.get("workers", []):
        status = str(worker.get("status") or "")
        if status == "active":
            reusable_worker_threads += 1
        elif status == "needs_attention":
            needs_attention_workers += 1
        elif status == WORKER_STATUS_RESULT_ONLY_COMPLETED:
            result_only_workers += 1
        elif status == WORKER_WAITING_STATUS:
            waiting_workers += 1
        for dispatch in worker.get("dispatches", []):
            if dispatch.get("runner_status") != "running":
                continue
            if pid_is_running(dispatch.get("runner_pid")):
                running_worker_processes += 1
                if not worker.get("session_id") or dispatch.get("worker_start_state") == WORKER_START_UNTRACKED:
                    running_workers_without_session += 1
            else:
                stale_running_workers += 1
    return {
        "needs_attention_workers": needs_attention_workers,
        "reusable_worker_threads": reusable_worker_threads,
        "result_only_workers": result_only_workers,
        "running_worker_processes": running_worker_processes,
        "running_workers_without_session": running_workers_without_session,
        "stale_running_workers": stale_running_workers,
        "waiting_workers": waiting_workers,
    }


def classify_worker_runner_failure(error: str, session_id: str) -> str:
    """Return a stable machine-readable detached worker failure phase."""

    if not error:
        return ""
    if "Update available" in error or "npm install -g @openai/codex" in error or "CODEX" in error and "Update" in error:
        return "codex_update_prompt"
    if "could not determine Codex worker session id" in error or not session_id:
        return "failed_before_thread"
    if "before emitting the completion sentinel" in error:
        return "failed_before_completion"
    return "worker_runner_failed"


def sync_queue_worker_run_state(queue: list[dict[str, Any]], workers: dict[str, Any]) -> bool:
    """Copy detached worker run status and session ids into queue items."""

    changed = False
    for item in queue:
        workorder_id = str(item.get("id") or "")
        if not workorder_id:
            continue
        worker, dispatch = find_worker_dispatch_by_workorder(workers, workorder_id)
        if not worker or not dispatch:
            continue
        if dispatch.get("session_id") and item.get("session_id") != dispatch["session_id"]:
            item["session_id"] = dispatch["session_id"]
            changed = True
        if dispatch.get("worker_lane") and item.get("dispatch_worker_lane") != dispatch["worker_lane"]:
            item["dispatch_worker_lane"] = dispatch["worker_lane"]
            changed = True
        if dispatch.get("conflict_key") and item.get("conflict_key") != dispatch["conflict_key"]:
            item["conflict_key"] = dispatch["conflict_key"]
            changed = True
        runner_status = dispatch.get("runner_status")
        if runner_status and item.get("worker_run_status") != runner_status:
            item["worker_run_status"] = runner_status
            item["updated_at"] = now_iso()
            changed = True
        if dispatch.get("worker_start_state") and item.get("worker_start_state") != dispatch["worker_start_state"]:
            item["worker_start_state"] = dispatch["worker_start_state"]
            changed = True
        if runner_status in {"failed", "lost"} and item.get("status") not in CLOSED_QUEUE_STATUSES:
            error = str(dispatch.get("runner_error") or "")
            session_id = str(dispatch.get("session_id") or worker.get("session_id") or "")
            failure_phase = str(dispatch.get("runner_failure_phase") or "") or classify_worker_runner_failure(error, session_id)
            if item.get("status") != "worker_infra_failed":
                item["status"] = "worker_infra_failed"
                item["needs_user"] = False
                item["next_action"] = "retry_worker"
                item["recommendation"] = "retry_worker"
                item["updated_at"] = now_iso()
                changed = True
            if item.get("worker_failure_phase") != failure_phase:
                item["worker_failure_phase"] = failure_phase
                changed = True
            if error and item.get("worker_infra_error") != error[:2000]:
                item["worker_infra_error"] = error[:2000]
                changed = True
            if not item.get("worker_infra_failed_at"):
                item["worker_infra_failed_at"] = now_iso()
                changed = True
        if dispatch.get("runner_run_id") and item.get("worker_run_id") != dispatch["runner_run_id"]:
            item["worker_run_id"] = dispatch["runner_run_id"]
            changed = True
    return changed


def unreported_worker_infra_failures(queue: list[dict[str, Any]], *, limit: int = 8) -> list[dict[str, Any]]:
    """Return worker runner failures that have not been surfaced to the operator yet."""

    failures: list[dict[str, Any]] = []
    for item in queue:
        if item.get("status") != "worker_infra_failed":
            continue
        if item.get("worker_infra_reported_at"):
            continue
        failures.append(item)
        if len(failures) >= limit:
            break
    return failures


def mark_worker_infra_failures_reported(queue: list[dict[str, Any]], failures: list[dict[str, Any]]) -> bool:
    """Mark worker infrastructure failures as reported."""

    failure_ids = {str(item.get("id") or "") for item in failures if item.get("id")}
    if not failure_ids:
        return False
    now = now_iso()
    changed = False
    for item in queue:
        if str(item.get("id") or "") not in failure_ids:
            continue
        if not item.get("worker_infra_reported_at"):
            item["worker_infra_reported_at"] = now
            item["updated_at"] = now
            changed = True
    return changed


def worker_session_id(worker: dict[str, Any]) -> str:
    """Return the best known Codex session id for a worker."""

    if worker.get("session_id"):
        return str(worker["session_id"])
    for dispatch in reversed(worker.get("dispatches", [])):
        if dispatch.get("session_id"):
            return str(dispatch["session_id"])
    return ""


def timestamp_sort_key(value: Any) -> str:
    """Return a stable sortable timestamp string."""

    return str(value or "")


def worker_latest_dispatch(worker: dict[str, Any]) -> dict[str, Any] | None:
    """Return the newest dispatch recorded on a worker."""

    dispatches = [dispatch for dispatch in worker.get("dispatches", []) if isinstance(dispatch, dict)]
    if not dispatches:
        return None
    return max(dispatches, key=lambda dispatch: timestamp_sort_key(dispatch.get("dispatched_at")))


def dispatch_identity(dispatch: dict[str, Any]) -> str:
    """Return a stable key for deduplicating dispatch history."""

    for key in ("runner_run_id", "workorder_id"):
        value = str(dispatch.get(key) or "")
        if value:
            return f"{key}:{value}"
    return compact_digest(json.dumps(dispatch, ensure_ascii=False, sort_keys=True))


def normalize_worker_registry_records(workers: dict[str, Any], queue: list[dict[str, Any]] | None = None) -> bool:
    """Merge duplicate registry records for the same App thread and worker lane."""

    records = workers.get("workers", [])
    if not isinstance(records, list):
        return False
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for worker in records:
        if not isinstance(worker, dict):
            continue
        session_id = worker_session_id(worker)
        if not session_id:
            continue
        lane = str(worker.get("worker_lane") or worker.get("conflict_key") or worker.get("owner_area") or "")
        if not lane:
            continue
        groups.setdefault((session_id, lane), []).append(worker)

    queue_by_id = {str(item.get("id") or ""): item for item in (queue or []) if isinstance(item, dict)}
    changed = False
    remove_ids: set[int] = set()
    for (_session_id, _lane), group in groups.items():
        if len(group) < 2:
            continue
        live_group = [worker for worker in group if not worker_is_retired(worker)]
        if not live_group:
            continue
        canonical = max(
            live_group,
            key=lambda worker: timestamp_sort_key(
                (worker_latest_dispatch(worker) or {}).get("dispatched_at")
                or worker.get("last_dispatch_at")
                or worker.get("created_at")
            ),
        )
        dispatches_by_key: dict[str, dict[str, Any]] = {}
        merged_audit: list[dict[str, Any]] = list(canonical.get("merged_registry_records") or [])
        for worker in group:
            for dispatch in worker.get("dispatches", []):
                if isinstance(dispatch, dict):
                    dispatches_by_key[dispatch_identity(dispatch)] = dispatch
            if worker is canonical:
                continue
            merged_audit.append(
                {
                    "display_name": worker.get("display_name", ""),
                    "last_workorder_id": worker.get("last_workorder_id", ""),
                    "owner_area": worker.get("owner_area", ""),
                    "status": worker.get("status", ""),
                    "merged_at": now_iso(),
                }
            )
            remove_ids.add(id(worker))
        merged_dispatches = sorted(dispatches_by_key.values(), key=lambda dispatch: timestamp_sort_key(dispatch.get("dispatched_at")))
        latest_dispatch = merged_dispatches[-1] if merged_dispatches else {}
        canonical["dispatches"] = merged_dispatches
        if merged_audit:
            canonical["merged_registry_records"] = merged_audit[-50:]
        for key in ("display_name", "owner_area", "worker_lane", "conflict_key"):
            if latest_dispatch.get(key):
                canonical[key] = latest_dispatch[key]
        if latest_dispatch.get("workorder_id"):
            canonical["last_workorder_id"] = latest_dispatch["workorder_id"]
        if latest_dispatch.get("dispatched_at"):
            canonical["last_dispatch_at"] = latest_dispatch["dispatched_at"]
        if latest_dispatch.get("session_id"):
            canonical["session_id"] = latest_dispatch["session_id"]

        latest_workorder_id = str(canonical.get("last_workorder_id") or "")
        latest_queue_item = queue_by_id.get(latest_workorder_id)
        latest_runner_status = str(latest_dispatch.get("runner_status") or "")
        if latest_runner_status == "running":
            clear_worker_waiting_state(canonical)
            canonical["status"] = "running"
            canonical["current_run_id"] = latest_dispatch.get("runner_run_id", "")
            canonical["current_workorder_id"] = latest_workorder_id
            canonical["runner_pid"] = latest_dispatch.get("runner_pid")
        elif latest_queue_item and latest_queue_item.get("status") == "needs_user":
            mark_worker_waiting_for_user(
                canonical,
                workorder_id=latest_workorder_id,
                item=latest_queue_item,
                synced_at=str(latest_queue_item.get("updated_at") or now_iso()),
            )
        elif latest_runner_status in {"failed", "lost"}:
            clear_worker_waiting_state(canonical)
            canonical["status"] = "needs_attention"
        else:
            clear_worker_waiting_state(canonical)
            canonical["status"] = "active"
            for key in ("current_run_id", "current_workorder_id", "runner_pid"):
                canonical.pop(key, None)
        changed = True

    if remove_ids:
        workers["workers"] = [worker for worker in records if id(worker) not in remove_ids]
        changed = True
    return changed


def read_codex_thread_record(session_id: str) -> dict[str, Any] | None:
    """Read a Codex App thread record from the local state DB."""

    if not session_id or not CODEX_STATE_DB_PATH.exists():
        return None
    try:
        with sqlite3.connect(CODEX_STATE_DB_PATH, timeout=5) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                """
                select id, rollout_path, title, cwd, archived, archived_at,
                       created_at, updated_at, created_at_ms, updated_at_ms, preview
                from threads
                where id = ?
                """,
                (session_id,),
            ).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row else None


def cached_codex_thread_record(session_id: str, cache: dict[str, dict[str, Any] | None]) -> dict[str, Any] | None:
    """Read a Codex thread record through a caller-owned cache."""

    if not session_id:
        return None
    if session_id not in cache:
        cache[session_id] = read_codex_thread_record(session_id)
    return cache[session_id]


def queue_item_has_archived_worker_thread(
    item: dict[str, Any],
    *,
    thread_cache: dict[str, dict[str, Any] | None] | None = None,
) -> bool:
    """Return whether a queue item's worker thread is already archived."""

    if item.get("worker_thread_archived"):
        return True
    session_id = str(item.get("session_id") or "")
    if not session_id or session_id in PROTECTED_THREAD_IDS:
        return False
    cache = thread_cache if thread_cache is not None else {}
    record = cached_codex_thread_record(session_id, cache)
    return bool(record and record.get("archived"))


def queue_item_is_stale_decision(
    item: dict[str, Any],
    *,
    thread_cache: dict[str, dict[str, Any] | None] | None = None,
) -> bool:
    """Return whether a needs_user item is stale because its worker thread is archived."""

    return item.get("status") == "needs_user" and queue_item_has_archived_worker_thread(item, thread_cache=thread_cache)


def reconcile_stale_decision_queue_items(queue: list[dict[str, Any]]) -> dict[str, Any]:
    """Move archived-thread needs_user items out of the current human decision inbox."""

    thread_cache: dict[str, dict[str, Any] | None] = {}
    changed: list[dict[str, Any]] = []
    checked_at = now_iso()
    for item in queue:
        if not queue_item_is_stale_decision(item, thread_cache=thread_cache):
            continue
        previous_status = str(item.get("status") or "")
        previous_next_action = str(item.get("next_action") or "")
        if item.get("kind") in STALE_DECISION_REVALIDATION_KINDS:
            item["status"] = "pending"
            item["needs_user"] = False
            item["next_action"] = "requeue_investigation"
            item["recommendation"] = "more_investigation"
            action = "requeued_for_revalidation"
        else:
            item["status"] = "close_candidate"
            item["needs_user"] = False
            item["next_action"] = "close_candidate"
            item["recommendation"] = "close_candidate"
            action = "moved_to_close_candidate"
        item["decision_freshness_action"] = action
        item["decision_freshness_checked_at"] = checked_at
        item["decision_freshness_previous_next_action"] = previous_next_action
        item["decision_freshness_previous_status"] = previous_status
        item["decision_freshness_reason"] = "worker thread is archived, so the queue item must not remain in the current human decision inbox"
        item["worker_thread_archived"] = True
        item["worker_thread_archived_at"] = item.get("worker_thread_archived_at") or checked_at
        item["worker_thread_archive_reason"] = item.get("worker_thread_archive_reason") or item["decision_freshness_reason"]
        item["updated_at"] = checked_at
        changed.append(
            {
                "action": action,
                "id": item.get("id"),
                "kind": item.get("kind"),
                "status": item.get("status"),
                "title": item.get("title") or item.get("display_name") or item.get("id"),
            }
        )
    return {
        "changed": changed,
        "changed_count": len(changed),
        "mutated": bool(changed),
        "requeued_count": len([item for item in changed if item.get("action") == "requeued_for_revalidation"]),
        "close_candidate_count": len([item for item in changed if item.get("action") == "moved_to_close_candidate"]),
    }


def recent_codex_thread_records(*, limit: int = 40) -> list[dict[str, Any]]:
    """Return recent unarchived Codex thread records for closure-signal lookup."""

    if not CODEX_STATE_DB_PATH.exists():
        return []
    try:
        with sqlite3.connect(CODEX_STATE_DB_PATH, timeout=5) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                select id, rollout_path, title, cwd, archived, archived_at,
                       created_at, updated_at, created_at_ms, updated_at_ms, preview
                from threads
                where archived = 0
                order by coalesce(updated_at_ms, updated_at * 1000) desc
                limit ?
                """,
                (limit,),
            ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def archive_codex_thread(session_id: str) -> dict[str, Any]:
    """Archive a Codex App thread in the local state DB."""

    if not session_id:
        return {"ok": False, "session_id": session_id, "archived": False, "reason": "missing session id"}
    if not CODEX_STATE_DB_PATH.exists():
        return {"ok": False, "session_id": session_id, "archived": False, "reason": "state DB missing"}
    now_seconds = int(time.time())
    now_ms = now_seconds * 1000
    try:
        with sqlite3.connect(CODEX_STATE_DB_PATH, timeout=5) as connection:
            cursor = connection.execute(
                """
                update threads
                set archived = 1,
                    archived_at = ?,
                    updated_at = ?,
                    updated_at_ms = ?
                where id = ? and archived = 0
                """,
                (now_seconds, now_seconds, now_ms, session_id),
            )
    except sqlite3.Error as exc:
        return {"ok": False, "session_id": session_id, "archived": False, "reason": str(exc)}
    if cursor.rowcount > 0:
        return {"ok": True, "session_id": session_id, "archived": True}

    record = read_codex_thread_record(session_id)
    if record and record.get("archived"):
        return {"ok": True, "session_id": session_id, "archived": True, "already_archived": True}
    if record:
        return {
            "ok": False,
            "session_id": session_id,
            "archived": False,
            "reason": "thread archive update did not affect the Codex state DB row",
        }
    return {"ok": False, "session_id": session_id, "archived": False, "reason": "thread record missing"}


def message_text(content: Any) -> str:
    """Extract display text from a Codex JSONL message content payload."""

    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict):
            value = item.get("text") or item.get("message") or ""
            if value:
                parts.append(str(value))
    return "\n".join(parts).strip()


def recent_rollout_lines(path: Path, *, tail_bytes: int = ROLLOUT_MESSAGE_TAIL_BYTES) -> list[str]:
    """Return recent JSONL lines without scanning huge Codex rollout files."""

    try:
        size = path.stat().st_size
        start = max(0, size - max(1, tail_bytes))
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            if start:
                handle.seek(start)
                handle.readline()
            return handle.readlines()
    except OSError:
        return []


def rollout_messages(
    record: dict[str, Any] | None,
    *,
    max_messages: int = 50,
    tail_bytes: int = ROLLOUT_MESSAGE_TAIL_BYTES,
) -> list[dict[str, str]]:
    """Read recent plaintext user/assistant messages from a Codex rollout JSONL."""

    if not record or not record.get("rollout_path"):
        return []
    path = Path(str(record["rollout_path"]))
    if not path.exists() or not path.is_file():
        return []
    messages: list[dict[str, str]] = []
    for line in recent_rollout_lines(path, tail_bytes=tail_bytes):
        if (
            '"type":"message"' not in line
            and '"type":"user_message"' not in line
            and '"type":"agent_message"' not in line
            and '"type":"task_complete"' not in line
        ):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        event_type = event.get("type")
        payload = event.get("payload") or {}
        role = ""
        text = ""
        if event_type == "response_item" and payload.get("type") == "message":
            role = str(payload.get("role") or "")
            text = message_text(payload.get("content"))
        elif event_type == "event_msg" and payload.get("type") == "user_message":
            role = "user"
            text = str(payload.get("message") or "")
        elif event_type == "event_msg" and payload.get("type") == "agent_message":
            role = "assistant"
            text = str(payload.get("message") or "")
        elif event_type == "event_msg" and payload.get("type") == "task_complete":
            role = "assistant"
            text = str(payload.get("last_agent_message") or "")
        if role and text:
            messages.append({"role": role, "text": text[-6000:]})
    return messages[-max_messages:]


def phrase_match(text: str, phrases: tuple[str, ...]) -> str:
    """Return the first phrase found in text, case-insensitively."""

    lowered = text.lower()
    for phrase in phrases:
        if phrase.lower() in lowered:
            return phrase
    return ""


def closure_signal_from_messages(messages: list[dict[str, str]], *, identifiers: list[str]) -> dict[str, str] | None:
    """Detect an explicit human closure signal in messages."""

    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        text = message.get("text", "")
        closure = phrase_match(text, THREAD_CLOSURE_PHRASES)
        if not closure:
            continue
        if phrase_match(text, THREAD_KEEP_PHRASES):
            continue
        if identifiers and not any(identifier and identifier in text for identifier in identifiers):
            continue
        return {"kind": "user_closure", "phrase": closure, "text": text[-500:]}
    return None


def own_thread_closure_signal(record: dict[str, Any] | None) -> dict[str, str] | None:
    """Detect closure when the user says the current worker thread is done inside that same thread."""

    return closure_signal_from_messages(rollout_messages(record, max_messages=100), identifiers=[])


def external_closure_signal(
    recent_records: list[dict[str, Any]],
    *,
    identifiers: list[str],
    own_thread_id: str,
) -> dict[str, str] | None:
    """Detect closure when another control/development thread names the worker or workorder."""

    for record in recent_records:
        if str(record.get("id") or "") == own_thread_id:
            continue
        signal = closure_signal_from_messages(rollout_messages(record, max_messages=100), identifiers=identifiers)
        if signal:
            signal["source_thread_id"] = str(record.get("id") or "")
            return signal
    return None


def protected_thread_record(record: dict[str, Any] | None) -> bool:
    """Return whether a Codex thread must never be auto-archived."""

    if not record:
        return False
    thread_id = str(record.get("id") or "")
    title = str(record.get("title") or record.get("preview") or "")
    if thread_id in PROTECTED_THREAD_IDS:
        return True
    return "route2048 / control-plane" in title or "automation-self-review" in title


def queue_item_by_id(queue: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Return queue items by id."""

    return {str(item.get("id")): item for item in queue if item.get("id")}


def result_status_for_worker_item(worker: dict[str, Any], item: dict[str, Any]) -> str:
    """Return the latest structured result status known for a worker queue item."""

    return str(item.get("result_status") or worker.get("waiting_result_status") or worker.get("last_result_status") or "")


def semantic_worker_integration_safe(worker: dict[str, Any], item: dict[str, Any]) -> bool:
    """Return whether a semantic completion can safely enter the integration lane."""

    result_status = result_status_for_worker_item(worker, item)
    if str(item.get("status") or "") in SEMANTIC_WORKER_INTEGRATION_QUEUE_STATUSES:
        return True
    if result_status in SEMANTIC_WORKER_INTEGRATION_RESULT_STATUSES:
        return True
    if str(item.get("next_action") or "") == "merge_to_develop":
        return True
    if str(item.get("recommendation") or "") == "merge_to_develop":
        return True
    return bool(item.get("result_commit_sha") or worker.get("last_result_commit_sha"))


def semantic_worker_archive_safe(worker: dict[str, Any], item: dict[str, Any]) -> bool:
    """Return whether a semantic completion can close and archive without integration."""

    queue_status = str(item.get("status") or "")
    result_status = result_status_for_worker_item(worker, item)
    if queue_status in SEMANTIC_WORKER_COMPLETE_QUEUE_STATUSES:
        return True
    return result_status in SEMANTIC_WORKER_COMPLETE_RESULT_STATUSES


def git_commit_is_ancestor(commit_sha: str, ref: str, *, cwd: Path) -> bool:
    """Return whether a commit is already contained in a git ref."""

    commit = commit_sha.strip()
    if not re.fullmatch(r"[0-9a-f]{7,40}", commit):
        return False
    completed = subprocess.run(
        ["git", "merge-base", "--is-ancestor", commit, ref],
        cwd=cwd,
        text=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return completed.returncode == 0


def result_commit_is_reflected_in_develop(item: dict[str, Any]) -> bool:
    """Return whether a queued committed result is already in canonical develop."""

    commit_sha = str(item.get("result_commit_sha") or "")
    if not commit_sha:
        return False
    return git_commit_is_ancestor(commit_sha, "develop", cwd=CANONICAL_PRODUCT_ROOT)


def semantic_worker_confidence(value: Any) -> float:
    """Return a bounded semantic cleanup confidence."""

    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, confidence))


def semantic_worker_lifecycle_override(
    base: dict[str, Any],
    worker: dict[str, Any],
    item: dict[str, Any],
    semantic: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Return a lifecycle override from an LLM semantic thread judgment when safe."""

    if not semantic or base.get("worker_status") != WORKER_WAITING_STATUS:
        return None
    action = str(semantic.get("action") or "")
    confidence = semantic_worker_confidence(semantic.get("confidence"))
    semantic_view = {
        "action": action,
        "confidence": confidence,
        "evidence_ja": str(semantic.get("evidence_ja") or "")[:800],
        "next_state_ja": str(semantic.get("next_state_ja") or "")[:800],
        "reason_ja": str(semantic.get("reason_ja") or "")[:1200],
        "version": SEMANTIC_WORKER_CLEANUP_VERSION,
    }
    if confidence < SEMANTIC_WORKER_CLEANUP_CONFIDENCE_MIN:
        return {
            **base,
            "action": "keep",
            "confidence": "medium",
            "reason": "semantic cleanup confidence is below the auto-archive threshold",
            "semantic_cleanup": semantic_view,
        }
    if action == "archive_complete" and semantic_worker_archive_safe(worker, item):
        return {
            **base,
            "action": "retire_and_archive",
            "archive_candidate": True,
            "confidence": "high",
            "queue_close_status": "closed_by_cleanup",
            "reason": "semantic cleanup judged the worker thread complete and structured state is safe to close",
            "retire_status": "retired_after_semantic_completion",
            "semantic_cleanup": semantic_view,
        }
    if action == "release_to_integration" and semantic_worker_integration_safe(worker, item):
        return {
            **base,
            "action": "release_to_integration_and_archive",
            "archive_candidate": True,
            "confidence": "high",
            "queue_release_status": "commit_ready",
            "reason": "semantic cleanup judged implementation complete and structured state can move to integration",
            "retire_status": "retired_after_semantic_integration_release",
            "semantic_cleanup": semantic_view,
        }
    if action == "request_result_update":
        return {
            **base,
            "action": "keep",
            "confidence": "medium",
            "reason": "semantic cleanup judged the conversation likely complete, but structured result metadata needs an update before archive",
            "semantic_cleanup": semantic_view,
        }
    if action in {"archive_complete", "release_to_integration"}:
        return {
            **base,
            "action": "keep",
            "confidence": "medium",
            "reason": "semantic cleanup found completion language, but structured result/integration gates are not safe yet",
            "semantic_cleanup": semantic_view,
        }
    if action in {"keep_waiting", "keep_working", "unclear"}:
        return {
            **base,
            "action": "keep",
            "reason": f"semantic cleanup chose {action}",
            "semantic_cleanup": semantic_view,
        }
    return None


def classify_worker_lifecycle(
    worker: dict[str, Any],
    *,
    queue_by_id: dict[str, dict[str, Any]],
    recent_thread_records: list[dict[str, Any]],
    semantic_judgments: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Classify whether a worker thread should be kept, reused, retired, or archived."""

    session_id = worker_session_id(worker)
    workorder_id = str(worker.get("waiting_workorder_id") or worker.get("last_workorder_id") or "")
    item = queue_by_id.get(workorder_id, {})
    record = read_codex_thread_record(session_id)
    thread_archived = bool(record and record.get("archived"))
    queue_status = str(item.get("status") or "")
    worker_status = str(worker.get("status") or "")
    thread_title = re.sub(r"\s+", " ", str((record or {}).get("title") or "")).strip()
    base = {
        "action": "keep",
        "archive_candidate": False,
        "closure_signal": None,
        "confidence": "low",
        "conflict_key": worker_routing_key(worker),
        "display_name": worker.get("display_name") or "",
        "owner_area": worker.get("owner_area") or "",
        "queue_status": queue_status,
        "reason": "",
        "session_id": session_id,
        "thread_archived": thread_archived,
        "thread_title": thread_title[:180],
        "worker_lane": worker.get("worker_lane") or "",
        "worker_status": worker_status,
        "workorder_id": workorder_id,
    }
    if not session_id:
        return {**base, "action": "keep", "reason": "no session id is known yet"}
    if protected_thread_record(record):
        return {**base, "action": "keep", "reason": "protected control-plane thread"}
    if worker.get("thread_archived_at") and worker_is_retired(worker) and thread_archived:
        return {**base, "action": "keep", "reason": "thread archive is already recorded in the worker registry and worker is retired"}
    if thread_archived and worker_is_retired(worker):
        return {**base, "action": "keep", "reason": "thread is already archived and worker is retired"}
    if worker_status in {"running", "needs_attention"}:
        return {**base, "action": "keep", "reason": f"worker status is {worker_status}"}
    semantic_override = semantic_worker_lifecycle_override(
        base,
        worker,
        item,
        (semantic_judgments or {}).get(session_id),
    )
    if semantic_override:
        return semantic_override
    if thread_archived and queue_status == MANUAL_ARCHIVE_QUEUE_BACKLOG_STATUS:
        if item.get("kind") in STALE_DECISION_REVALIDATION_KINDS:
            return {
                **base,
                "action": "retire_manual_archive",
                "archive_candidate": True,
                "confidence": "high",
                "reason": "worker thread was archived while the queue item still needed a user; revalidate before showing it as a current decision",
                "retire_status": MANUAL_ARCHIVE_RETIRE_STATUS,
                "queue_revalidate_status": "pending",
            }
        return {
            **base,
            "action": "retire_manual_archive",
            "archive_candidate": True,
            "confidence": "high",
            "reason": "worker thread was archived while the queue item still needed a user; move it out of the current decision inbox",
            "retire_status": MANUAL_ARCHIVE_RETIRE_STATUS,
            "queue_close_status": "close_candidate",
        }
    if thread_archived and queue_status in CLOSED_QUEUE_STATUSES:
        return {
            **base,
            "action": "retire_manual_archive",
            "archive_candidate": True,
            "confidence": "high",
            "reason": f"worker thread was manually archived and queue item is already closed as {queue_status}",
            "retire_status": MANUAL_ARCHIVE_RETIRE_STATUS,
            "queue_close_status": queue_status,
        }
    if thread_archived and queue_status == "close_candidate":
        return {
            **base,
            "action": "retire_manual_archive",
            "archive_candidate": True,
            "confidence": "high",
            "reason": "worker thread was manually archived and queue item is a close candidate",
            "retire_status": MANUAL_ARCHIVE_RETIRE_STATUS,
            "queue_close_status": "closed_by_cleanup",
        }
    if thread_archived and worker_status == "active":
        return {
            **base,
            "action": "retire_manual_archive",
            "archive_candidate": True,
            "confidence": "high",
            "reason": "idle worker thread was manually archived in Codex App",
            "retire_status": MANUAL_ARCHIVE_RETIRE_STATUS,
        }
    if thread_archived:
        return {**base, "action": "keep", "reason": "thread is already archived"}
    if worker_is_retired(worker):
        return {
            **base,
            "action": "archive_thread",
            "archive_candidate": True,
            "confidence": "high",
            "reason": "worker is already retired",
            "retire_status": str(worker.get("status") or "retired"),
        }
    if queue_status in CLOSED_QUEUE_STATUSES:
        return {
            **base,
            "action": "retire_and_archive",
            "archive_candidate": True,
            "confidence": "high",
            "reason": f"queue item is already closed as {queue_status}",
            "retire_status": "retired_after_queue_closed",
            "queue_close_status": queue_status,
        }
    if queue_status == "commit_ready" and result_commit_is_reflected_in_develop(item):
        return {
            **base,
            "action": "retire_and_archive",
            "archive_candidate": True,
            "confidence": "high",
            "reason": "committed result is already reflected in canonical develop",
            "retire_status": "retired_after_reflected_commit",
            "queue_close_status": "completed",
        }
    if queue_status == "close_candidate":
        return {
            **base,
            "action": "retire_and_archive",
            "archive_candidate": True,
            "confidence": "high",
            "reason": "queue item is a close candidate and no user decision is needed",
            "retire_status": "retired_after_close_candidate",
            "queue_close_status": "closed_by_cleanup",
        }
    identifiers = [value for value in [session_id, workorder_id, str(item.get("title") or "")] if value]
    closure = own_thread_closure_signal(record) or external_closure_signal(
        recent_thread_records,
        identifiers=identifiers,
        own_thread_id=session_id,
    )
    base = {**base, "closure_signal": closure}
    if worker_status == WORKER_WAITING_STATUS:
        if closure:
            return {
                **base,
                "action": "retire_and_archive",
                "archive_candidate": True,
                "confidence": "high",
                "reason": "human closure signal found in Codex conversation",
                "retire_status": "retired_by_user",
                "queue_close_status": "closed_by_user",
            }
        semantic_override = semantic_worker_lifecycle_override(
            base,
            worker,
            item,
            (semantic_judgments or {}).get(session_id),
        )
        if semantic_override:
            return semantic_override
        return {**base, "action": "keep", "reason": "waiting for a user decision"}
    if closure:
        return {
            **base,
            "action": "retire_and_archive",
            "archive_candidate": True,
            "confidence": "high",
            "reason": "human closure signal found in Codex conversation",
            "retire_status": "retired_by_user",
            "queue_close_status": "closed_by_user",
        }
    semantic_override = semantic_worker_lifecycle_override(
        base,
        worker,
        item,
        (semantic_judgments or {}).get(session_id),
    )
    if semantic_override:
        return semantic_override
    if worker_status == "active":
        return {**base, "action": "reusable", "reason": "active worker can be reused for the same lane"}
    return {**base, "action": "keep", "reason": f"no cleanup rule matched for status {worker_status or '-'}"}


def worker_lifecycle_evaluations(
    queue: list[dict[str, Any]],
    workers: dict[str, Any],
    *,
    semantic_judgments: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return lifecycle evaluations for all known workers."""

    queue_by_id = queue_item_by_id(queue)
    recent_records = recent_codex_thread_records()
    return [
        classify_worker_lifecycle(
            worker,
            queue_by_id=queue_by_id,
            recent_thread_records=recent_records,
            semantic_judgments=semantic_judgments,
        )
        for worker in workers.get("workers", [])
    ]


def worker_lifecycle_worker_by_session(workers: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return workers by Codex session id."""

    return {worker_session_id(worker): worker for worker in workers.get("workers", []) if worker_session_id(worker)}


def semantic_worker_cleanup_cache_key(
    worker: dict[str, Any],
    item: dict[str, Any],
    record: dict[str, Any] | None,
    messages: list[dict[str, str]],
) -> str:
    """Return a stable cache key for a semantic worker cleanup judgment."""

    payload = {
        "item": {
            "id": str(item.get("id") or ""),
            "result_digest": str(item.get("result_digest") or ""),
            "result_status": str(item.get("result_status") or ""),
            "status": str(item.get("status") or ""),
            "updated_at": str(item.get("updated_at") or ""),
        },
        "messages_digest": compact_digest(json.dumps(messages[-12:], ensure_ascii=False, sort_keys=True)),
        "record": {
            "id": str((record or {}).get("id") or ""),
            "updated_at_ms": str((record or {}).get("updated_at_ms") or ""),
        },
        "version": SEMANTIC_WORKER_CLEANUP_VERSION,
        "worker": {
            "last_result_status": str(worker.get("last_result_status") or ""),
            "session_id": worker_session_id(worker),
            "status": str(worker.get("status") or ""),
            "waiting_workorder_id": str(worker.get("waiting_workorder_id") or ""),
        },
    }
    return compact_digest(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def semantic_worker_cleanup_state() -> dict[str, Any]:
    """Return persisted semantic worker cleanup state."""

    state = state_payload()
    section = state.get("semantic_worker_cleanup")
    if not isinstance(section, dict):
        return {"judge_cache": {}}
    if not isinstance(section.get("judge_cache"), dict):
        section["judge_cache"] = {}
    return section


def cached_semantic_worker_judgment(cache_key: str) -> dict[str, Any] | None:
    """Return a cached semantic worker cleanup judgment."""

    value = semantic_worker_cleanup_state().get("judge_cache", {}).get(cache_key)
    if not isinstance(value, dict):
        return None
    if value.get("version") != SEMANTIC_WORKER_CLEANUP_VERSION:
        return None
    return value


def record_semantic_worker_judgments(entries: list[dict[str, Any]]) -> None:
    """Persist semantic worker cleanup judgments."""

    if not entries:
        return
    state = state_payload()
    section = state.setdefault("semantic_worker_cleanup", {})
    cache = section.setdefault("judge_cache", {})
    if not isinstance(cache, dict):
        cache = {}
        section["judge_cache"] = cache
    for entry in entries:
        cache_key = str(entry.get("cache_key") or "")
        judgment = entry.get("judgment")
        if not cache_key or not isinstance(judgment, dict):
            continue
        cache[cache_key] = {
            **judgment,
            "cached_at": now_iso(),
            "version": SEMANTIC_WORKER_CLEANUP_VERSION,
        }
    if len(cache) > 240:
        for key in list(cache.keys())[: len(cache) - 240]:
            del cache[key]
    section["last_judged_at"] = now_iso()
    write_state_payload(state)


def semantic_worker_message_card(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Return a compact chronological message card for LLM worker cleanup."""

    cards: list[dict[str, str]] = []
    for message in messages[-10:]:
        cards.append(
            {
                "role": str(message.get("role") or ""),
                "text": str(message.get("text") or "")[-1400:],
            }
        )
    return cards


def semantic_worker_cleanup_card(
    worker: dict[str, Any],
    item: dict[str, Any],
    record: dict[str, Any] | None,
    messages: list[dict[str, str]],
) -> dict[str, Any]:
    """Return a compact worker card for semantic lifecycle cleanup."""

    return {
        "changed_files": list(item.get("changed_files") or [])[:16] if isinstance(item.get("changed_files"), list) else [],
        "display_name": str(worker.get("display_name") or item.get("display_name") or "")[:240],
        "last_result_path": str(worker.get("last_result_path") or item.get("result_path") or ""),
        "latest_messages_chronological": semantic_worker_message_card(messages),
        "queue": {
            "id": str(item.get("id") or ""),
            "kind": str(item.get("kind") or ""),
            "needs_user": bool(item.get("needs_user")),
            "next_action": str(item.get("next_action") or ""),
            "recommendation": str(item.get("recommendation") or ""),
            "result_commit_sha": str(item.get("result_commit_sha") or ""),
            "result_status": str(item.get("result_status") or ""),
            "result_summary": str(item.get("result_summary") or "")[:1200],
            "result_user_message_ja": str(item.get("result_user_message_ja") or "")[:1600],
            "status": str(item.get("status") or ""),
            "title": str(item.get("title") or item.get("summary") or "")[:500],
        },
        "session_id": worker_session_id(worker),
        "thread": {
            "archived": bool((record or {}).get("archived")),
            "preview": str((record or {}).get("preview") or "")[:500],
            "title": str((record or {}).get("title") or "")[:240],
            "updated_at": str((record or {}).get("updated_at") or ""),
        },
        "worker": {
            "last_result_status": str(worker.get("last_result_status") or ""),
            "status": str(worker.get("status") or ""),
            "waiting_next_action": str(worker.get("waiting_next_action") or ""),
            "waiting_reason": str(worker.get("waiting_reason") or "")[:1600],
            "waiting_result_status": str(worker.get("waiting_result_status") or ""),
            "waiting_workorder_id": str(worker.get("waiting_workorder_id") or ""),
        },
    }


def run_semantic_worker_cleanup_llm_judge(cards: list[dict[str, Any]]) -> dict[str, Any]:
    """Ask Codex to classify worker conversations for lifecycle cleanup."""

    codex_path = shutil.which("codex")
    if not codex_path:
        return {"ok": False, "decisions": [], "reason": "codex CLI が見つからないため、semantic cleanup を実行できませんでした。"}
    prompt_payload = {
        "classification_policy": {
            "archive_complete": "The thread is clearly done or superseded, no operator answer is pending, and the structured queue/result state already represents a closable terminal outcome.",
            "release_to_integration": "The worker conversation shows implementation is complete, and the structured queue/result state indicates a committed fix or merge result that should move to develop integration.",
            "request_result_update": "The conversation appears complete, but the structured result JSON/queue metadata is stale or missing, so the worker should update the result before archival.",
            "keep_waiting": "The latest meaningful state asks for user approval, product decision, deploy/provider/security/auth/payments/DB/dependency/secret judgment, or another human answer.",
            "keep_working": "The worker still appears to be actively working or has not finished.",
            "unclear": "The conversation is ambiguous; do not archive.",
        },
        "safety_rules": [
            "Infer from the conversation, not from fixed phrases alone.",
            "Never archive merely because the user has gone silent.",
            "If the latest assistant message asks a question or says approval is required, choose keep_waiting unless a later user approval and completed implementation are visible.",
            "If the structured status is approval_required, fix_blocked, merge_blocked, or staging_deploy_blocked and the later conversation does not clearly complete the work, choose keep_waiting.",
            "Use request_result_update when the conversation says work was implemented but the queue/result metadata still reflects the older blocked or approval-required state.",
            "The caller will enforce git/result safety gates; your job is semantic classification and concise Japanese rationale.",
        ],
        "workers": cards,
    }
    prompt = (
        "You are the semantic worker lifecycle judge for the route2048 automation control plane.\n"
        "Classify each worker thread so stale completed conversations can be archived without losing unfinished integration work.\n"
        "Return exactly one decision for each input worker session_id. Return only JSON matching the schema.\n\n"
        f"{json.dumps(prompt_payload, ensure_ascii=False, indent=2)}\n"
    )
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".schema.json", delete=False) as schema_file:
        json.dump(SEMANTIC_WORKER_CLEANUP_SCHEMA, schema_file, ensure_ascii=False)
        schema_path = schema_file.name
    output_path = ""
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as output_file:
            output_path = output_file.name
        completed = subprocess.run(
            [
                codex_path,
                "exec",
                "-C",
                str(AUTOMATION_ROOT),
                "-s",
                "read-only",
                "--ephemeral",
                "--color",
                "never",
                "--output-schema",
                schema_path,
                "--output-last-message",
                output_path,
                "-",
            ],
            cwd=WORKSPACE_ROOT,
            input=prompt,
            text=True,
            capture_output=True,
            timeout=SEMANTIC_WORKER_CLEANUP_TIMEOUT_SECONDS,
            check=False,
        )
        output_text = ""
        if output_path:
            try:
                output_text = Path(output_path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                output_text = ""
        parsed = parse_json_object(output_text) or parse_json_object(completed.stdout) or parse_json_object(completed.stderr)
        if completed.returncode != 0 or not parsed:
            tail = (completed.stdout + completed.stderr)[-1000:]
            return {"ok": False, "decisions": [], "reason": f"semantic cleanup LLM が JSON を返せませんでした: {tail}"}
        decisions = parsed.get("decisions")
        return {"ok": True, "decisions": decisions if isinstance(decisions, list) else [], "reason": ""}
    except subprocess.TimeoutExpired:
        return {"ok": False, "decisions": [], "reason": "semantic cleanup LLM がタイムアウトしました。"}
    finally:
        Path(schema_path).unlink(missing_ok=True)
        if output_path:
            Path(output_path).unlink(missing_ok=True)


def semantic_worker_cleanup_judgments(
    queue: list[dict[str, Any]],
    workers: dict[str, Any],
    evaluations: list[dict[str, Any]],
    *,
    max_workers: int,
    persist_judgments: bool,
) -> dict[str, Any]:
    """Return semantic lifecycle judgments for waiting worker threads."""

    queue_by_id = queue_item_by_id(queue)
    worker_by_session = worker_lifecycle_worker_by_session(workers)
    cards: list[dict[str, Any]] = []
    cache_entries: list[dict[str, Any]] = []
    judgments_by_session: dict[str, dict[str, Any]] = {}
    considered = 0
    for evaluation in evaluations:
        if len(cards) >= max(0, max_workers):
            break
        if evaluation.get("archive_candidate") or evaluation.get("worker_status") != WORKER_WAITING_STATUS:
            continue
        session_id = str(evaluation.get("session_id") or "")
        worker = worker_by_session.get(session_id)
        item = queue_by_id.get(str(evaluation.get("workorder_id") or ""), {})
        if not worker or not item:
            continue
        record = read_codex_thread_record(session_id)
        if protected_thread_record(record):
            continue
        messages = rollout_messages(record, max_messages=40)
        if not messages:
            continue
        considered += 1
        cache_key = semantic_worker_cleanup_cache_key(worker, item, record, messages)
        cached = cached_semantic_worker_judgment(cache_key)
        if cached:
            judgments_by_session[session_id] = cached
            continue
        card = semantic_worker_cleanup_card(worker, item, record, messages)
        card["cache_key"] = cache_key
        cards.append(card)

    llm_payload = {"ok": True, "decisions": [], "reason": ""}
    if cards:
        llm_payload = run_semantic_worker_cleanup_llm_judge(cards)
        cards_by_session = {str(card.get("session_id") or ""): card for card in cards}
        for decision in llm_payload.get("decisions", []):
            if not isinstance(decision, dict):
                continue
            session_id = str(decision.get("session_id") or "")
            card = cards_by_session.get(session_id)
            if not card:
                continue
            judgment = {
                **decision,
                "cache_key": card["cache_key"],
                "version": SEMANTIC_WORKER_CLEANUP_VERSION,
            }
            judgments_by_session[session_id] = judgment
            cache_entries.append({"cache_key": card["cache_key"], "judgment": judgment})
        if persist_judgments:
            record_semantic_worker_judgments(cache_entries)

    return {
        "cache_hits": max(0, len(judgments_by_session) - len(cache_entries)),
        "considered": considered,
        "enabled": True,
        "judged": len(judgments_by_session),
        "judgments_by_session": judgments_by_session,
        "llm": llm_payload,
        "uncached": len(cards),
        "version": SEMANTIC_WORKER_CLEANUP_VERSION,
    }


def apply_worker_lifecycle_cleanup(
    queue: list[dict[str, Any]],
    workers: dict[str, Any],
    evaluations: list[dict[str, Any]],
    *,
    max_archives: int,
) -> dict[str, Any]:
    """Apply high-confidence worker retirement and Codex App thread archival."""

    queue_by_id = queue_item_by_id(queue)
    applied: list[dict[str, Any]] = []
    now = now_iso()
    worker_by_session = {worker_session_id(worker): worker for worker in workers.get("workers", []) if worker_session_id(worker)}
    for evaluation in [item for item in evaluations if item.get("archive_candidate")][:max_archives]:
        session_id = str(evaluation.get("session_id") or "")
        worker = worker_by_session.get(session_id)
        if not worker:
            continue
        workorder_id = str(evaluation.get("workorder_id") or "")
        queue_item = queue_by_id.get(workorder_id)
        queue_close_status = str(evaluation.get("queue_close_status") or "")
        queue_backlog_status = str(evaluation.get("queue_backlog_status") or "")
        queue_revalidate_status = str(evaluation.get("queue_revalidate_status") or "")
        queue_release_status = str(evaluation.get("queue_release_status") or "")
        if queue_item and queue_close_status:
            queue_item["status"] = queue_close_status
            queue_item["needs_user"] = False
            queue_item["next_action"] = "no_action"
            queue_item["recommendation"] = "no_action"
            queue_item["closed_at"] = now
            queue_item["closed_reason"] = str(evaluation.get("reason") or "")
            queue_item["closed_by"] = "worker_lifecycle_cleanup"
            queue_item["updated_at"] = now
        if queue_item and queue_backlog_status:
            queue_item["status"] = queue_backlog_status
            queue_item["needs_user"] = True
            queue_item["decision_surface"] = "control_plane"
            queue_item["worker_thread_archived"] = True
            queue_item["worker_thread_archived_at"] = now
            queue_item["worker_thread_archive_reason"] = str(evaluation.get("reason") or "")
            queue_item["updated_at"] = now
        if queue_item and queue_revalidate_status:
            queue_item["status"] = queue_revalidate_status
            queue_item["needs_user"] = False
            queue_item["next_action"] = "requeue_investigation"
            queue_item["recommendation"] = "more_investigation"
            queue_item["decision_freshness_status"] = "stale_archived_worker_requeued"
            queue_item["decision_freshness_checked_at"] = now
            queue_item["decision_freshness_reason"] = str(evaluation.get("reason") or "")
            queue_item["worker_thread_archived"] = True
            queue_item["worker_thread_archived_at"] = now
            queue_item["worker_thread_archive_reason"] = str(evaluation.get("reason") or "")
            queue_item["updated_at"] = now
        if queue_item and queue_release_status:
            queue_item["status"] = queue_release_status
            queue_item["needs_user"] = False
            queue_item["next_action"] = "merge_to_develop"
            queue_item["recommendation"] = "merge_to_develop"
            queue_item["semantic_cleanup_action"] = str((evaluation.get("semantic_cleanup") or {}).get("action") or "")
            queue_item["semantic_cleanup_at"] = now
            queue_item["semantic_cleanup_reason"] = str((evaluation.get("semantic_cleanup") or {}).get("reason_ja") or evaluation.get("reason") or "")[:1200]
            queue_item["updated_at"] = now
        if evaluation.get("action") in {"retire_and_archive", "retire_manual_archive", "release_to_integration_and_archive"}:
            clear_worker_waiting_state(worker)
            worker.pop("current_run_id", None)
            worker.pop("current_workorder_id", None)
            worker.pop("runner_pid", None)
            worker["status"] = str(evaluation.get("retire_status") or "retired")
            worker["retired_at"] = now
            worker["retired_reason"] = str(evaluation.get("reason") or "")
            worker["retired_by"] = "worker_lifecycle_cleanup"
        archive_result = archive_codex_thread(session_id)
        if archive_result.get("archived"):
            worker["thread_archived_at"] = now
            worker["thread_archive_reason"] = str(evaluation.get("reason") or "")
            worker.pop("thread_archive_error_at", None)
            worker.pop("thread_archive_error", None)
        else:
            worker.pop("thread_archived_at", None)
            worker["thread_archive_error_at"] = now
            worker["thread_archive_error"] = str(archive_result.get("reason") or "thread archive did not complete")
        applied.append({**evaluation, "archive_result": archive_result})
    return {
        "applied": applied,
        "applied_count": len(applied),
        "mutated": bool(applied),
    }


def write_worker_cleanup_report(evaluations: list[dict[str, Any]], applied: list[dict[str, Any]], *, dry_run: bool) -> Path:
    """Write a worker lifecycle cleanup report."""

    if not RUNTIME_REPORTS_ENABLED:
        return runtime_report_reference_path()
    path = report_path("worker-lifecycle-cleanup.md")
    candidates = [item for item in evaluations if item.get("archive_candidate")]
    lines = [
        "# Worker Lifecycle Cleanup",
        "",
        f"Date: {now_iso()}",
        f"Dry run: {dry_run}",
        "",
        "## Summary",
        "",
        f"- evaluated: {len(evaluations)}",
        f"- archive_candidates: {len(candidates)}",
        f"- archived_or_retired: {len(applied)}",
        "",
        "## Archive Candidates",
        "",
    ]
    if candidates:
        for item in candidates:
            lines.append(
                f"- {item.get('display_name') or item.get('session_id')}: "
                f"{item.get('action')} / {item.get('reason')} / session {item.get('session_id')}"
            )
    else:
        lines.append("- none")
    lines.extend(["", "## Applied", ""])
    if applied:
        for item in applied:
            archive_result = item.get("archive_result") or {}
            lines.append(
                f"- {item.get('session_id')}: {item.get('action')} / "
                f"archived={archive_result.get('archived')} / reason={item.get('reason')}"
            )
    else:
        lines.append("- none")
    lines.extend(["", "## Kept Or Reusable", ""])
    for item in evaluations:
        if item.get("archive_candidate"):
            continue
        semantic = item.get("semantic_cleanup") or {}
        semantic_suffix = ""
        if semantic:
            semantic_suffix = (
                f" / semantic={semantic.get('action')} "
                f"confidence={semantic.get('confidence')} "
                f"reason={semantic.get('reason_ja')}"
            )
        lines.append(
            f"- {item.get('display_name') or item.get('session_id') or '-'}: "
            f"{item.get('action')} / {item.get('reason')}{semantic_suffix}"
        )
    write_text(path, "\n".join(lines) + "\n")
    return path


def worker_cleanup_payload(args: argparse.Namespace, *, write_report: bool) -> dict[str, Any]:
    """Evaluate and optionally apply worker lifecycle cleanup."""

    queue = read_queue()
    workers = load_workers()
    evaluations = worker_lifecycle_evaluations(queue, workers)
    candidates = [item for item in evaluations if item.get("archive_candidate")]
    semantic_payload = {
        "enabled": False,
        "judgments_by_session": {},
        "reason": "semantic worker cleanup disabled or unnecessary",
    }
    if (
        not getattr(args, "disable_semantic_worker_cleanup", False)
        and int(getattr(args, "max_semantic_worker_cleanup", SEMANTIC_WORKER_CLEANUP_MAX_WORKERS)) > 0
    ):
        semantic_payload = semantic_worker_cleanup_judgments(
            queue,
            workers,
            evaluations,
            max_workers=int(getattr(args, "max_semantic_worker_cleanup", SEMANTIC_WORKER_CLEANUP_MAX_WORKERS)),
            persist_judgments=not args.dry_run,
        )
        semantic_judgments = semantic_payload.get("judgments_by_session") or {}
        if semantic_judgments:
            evaluations = worker_lifecycle_evaluations(queue, workers, semantic_judgments=semantic_judgments)
            candidates = [item for item in evaluations if item.get("archive_candidate")]
    apply_cleanup = bool(getattr(args, "apply_worker_cleanup", False)) and not args.dry_run
    cleanup_result = (
        apply_worker_lifecycle_cleanup(
            queue,
            workers,
            evaluations,
            max_archives=int(getattr(args, "max_worker_archives", MAX_WORKER_ARCHIVES_PER_RUN)),
        )
        if apply_cleanup and candidates
        else {"applied": [], "applied_count": 0, "mutated": False}
    )
    if cleanup_result["mutated"]:
        write_queue(queue)
        write_json(WORKERS_PATH, workers)
    report = write_worker_cleanup_report(evaluations, cleanup_result["applied"], dry_run=not apply_cleanup) if write_report else None
    return {
        "ok": True,
        "mutated": bool(cleanup_result["mutated"]),
        "action": "worker_cleanup",
        "applied": cleanup_result["applied"],
        "applied_count": cleanup_result["applied_count"],
        "archive_candidates": candidates,
        "candidate_count": len(candidates),
        "dry_run": not apply_cleanup,
        "evaluations": evaluations,
        "report_path": workspace_relative(report) if report else None,
        "semantic_cleanup": {
            key: value
            for key, value in semantic_payload.items()
            if key != "judgments_by_session"
        },
    }


def semantic_result_update_evaluation(evaluations: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the first worker that should refresh stale result metadata."""

    for evaluation in evaluations:
        semantic = evaluation.get("semantic_cleanup") or {}
        if semantic.get("action") != "request_result_update":
            continue
        if evaluation.get("archive_candidate"):
            continue
        if evaluation.get("worker_status") != WORKER_WAITING_STATUS:
            continue
        if not evaluation.get("session_id") or not evaluation.get("workorder_id"):
            continue
        return evaluation
    return None


def semantic_result_update_evaluations(evaluations: list[dict[str, Any]], *, max_updates: int) -> list[dict[str, Any]]:
    """Return workers that should refresh stale result metadata."""

    selected: list[dict[str, Any]] = []
    seen_sessions: set[str] = set()
    for evaluation in evaluations:
        if len(selected) >= max(0, max_updates):
            break
        semantic = evaluation.get("semantic_cleanup") or {}
        if semantic.get("action") != "request_result_update":
            continue
        if evaluation.get("archive_candidate"):
            continue
        if evaluation.get("worker_status") != WORKER_WAITING_STATUS:
            continue
        session_id = str(evaluation.get("session_id") or "")
        workorder_id = str(evaluation.get("workorder_id") or "")
        if not session_id or not workorder_id or session_id in seen_sessions:
            continue
        selected.append(evaluation)
        seen_sessions.add(session_id)
    return selected


def worker_result_update_prompt(item: dict[str, Any], workorder_path: Path, evaluation: dict[str, Any]) -> str:
    """Build a prompt asking an existing worker to update stale result metadata."""

    semantic = evaluation.get("semantic_cleanup") or {}
    result_path = result_path_for_workorder_id(item["id"])
    return "\n".join(
        [
            f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
            "",
            "Continue this route2048 worker thread only far enough to update the stale result JSON.",
            "",
            f"Workorder: {workspace_relative(workorder_path)}",
            f"Result file: {workspace_relative(result_path)}",
            f"Canonical checkout: {workspace_relative(CANONICAL_PRODUCT_ROOT)}",
            f"Automation product worktree: {workspace_relative(PRODUCT_ROOT)}",
            "",
            "Why this is needed:",
            f"- Semantic cleanup judged this conversation as: {semantic.get('action', '')}",
            f"- Reason: {semantic.get('reason_ja', '')}",
            f"- Evidence: {semantic.get('evidence_ja', '')}",
            "",
            "Instructions:",
            "- Reuse prior context from this same worker thread.",
            "- Do not start a new broad investigation or new implementation.",
            "- Do not edit product source unless you must correct a tiny result-reporting artifact in the current workorder boundary.",
            "- Do not deploy, run Docker, run migrations, touch secrets, mutate provider state, push, or use git add .",
            "- Inspect the current worktree and the prior conversation only as needed to make the result JSON accurate.",
            "- Write exactly one current result JSON at the Result file path.",
            "- If the prior work truly implemented a fix and committed it in the automation product worktree, use status `fix_committed` or `merge_resolved` as appropriate, needs_user false, next_action `merge_to_develop`, and include commit_sha plus changed_files.",
            "- If the prior work only investigated and still needs an operator decision, keep status `approval_required` or another accurate blocked status with needs_user true.",
            "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, commit_sha if committed, verification, needs_user, risk, next_action.",
            USER_MESSAGE_JA_PROMPT_INSTRUCTION,
            USER_MESSAGE_JA_FINAL_INSTRUCTION,
        ]
    )


def request_worker_result_update(evaluation: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """Resume a semantically complete worker so it can refresh stale result JSON."""

    queue = read_queue()
    workers = load_workers()
    workorder_id = str(evaluation.get("workorder_id") or "")
    item_index = find_queue_item_index(queue, workorder_id)
    if item_index is None:
        return {
            "ok": True,
            "mutated": False,
            "action": "request_worker_result_update",
            "reason": f"queue item not found for {workorder_id}",
            "selected_item": {"id": workorder_id},
        }
    item = enrich_item_worker_routing(queue[item_index])
    session_id = str(evaluation.get("session_id") or "")
    worker = find_worker_by_session(workers, session_id)
    if not worker:
        return {
            "ok": True,
            "mutated": False,
            "action": "request_worker_result_update",
            "reason": f"worker session not found: {session_id}",
            "selected_item": item,
        }
    workorder_path = workorder_path_for(item)
    if not workorder_path.exists() and not args.dry_run:
        write_json(workorder_path, build_workorder(item))
    prompt = worker_result_update_prompt(item, workorder_path, evaluation)
    if args.dry_run:
        return {
            "ok": True,
            "mutated": False,
            "action": "request_worker_result_update",
            "selected_item": item,
            "session_id": session_id,
            "worker_prompt_sha256_16": compact_digest(prompt),
            "workorder_path": workspace_relative(workorder_path),
        }
    dispatch_args = argparse.Namespace(
        allow_merge_resolution=False,
        allow_product_commit=False,
        allow_staging_release=False,
        approval_policy=args.approval_policy,
        display_name=item.get("display_name") or display_name_for_item(item),
        dry_run=False,
        no_reuse=False,
        conflict_key=item["conflict_key"],
        owner_area=item["dispatch_owner_area"],
        prompt=prompt,
        sandbox=args.sandbox,
        session_id=session_id,
        timeout_seconds=args.timeout_seconds,
        wait_workers=args.wait_workers,
        worker_lane=item["dispatch_worker_lane"],
        workorder_id=item["id"],
    )
    dispatch_result = worker_dispatch(dispatch_args)
    timestamp = now_iso()
    item["attempts"] = int(item.get("attempts", 0)) + 1
    item["display_name"] = dispatch_result["display_name"]
    item["result_update_requested_at"] = timestamp
    item["result_update_reason"] = str((evaluation.get("semantic_cleanup") or {}).get("reason_ja") or "")[:1200]
    item["reused_existing_worker"] = dispatch_result["reused_existing_worker"]
    item["session_id"] = dispatch_result["session_id"]
    item["status"] = "result_requested"
    item["updated_at"] = timestamp
    item["worker_run_status"] = dispatch_result.get("runner_status", "completed")
    item["worker_start_state"] = dispatch_result.get("worker_start_state", "")
    item["worker_run_id"] = dispatch_result.get("dispatch", {}).get("runner_run_id", "")
    item["workorder_path"] = workspace_relative(workorder_path)
    queue[item_index] = item
    write_queue(queue)
    report = write_run_report(
        "request_worker_result_update",
        item,
        dispatch_result,
        ["Requested a stale result JSON update from the same worker thread after semantic cleanup."],
    )
    notification = notify_gmail(
        action="request_worker_result_update",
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
        "action": "request_worker_result_update",
        "notification": notification,
        "report_path": workspace_relative(report),
        "selected_item": item,
        "session_id": dispatch_result["session_id"],
        "worker_run_status": dispatch_result.get("runner_status", ""),
        "worker_start_state": dispatch_result.get("worker_start_state", ""),
        "workorder_path": workspace_relative(workorder_path),
    }


def request_worker_result_updates_batch(
    evaluations: list[dict[str, Any]],
    args: argparse.Namespace,
    *,
    max_updates: int,
) -> dict[str, Any]:
    """Request stale result JSON updates from multiple existing worker threads."""

    selected = semantic_result_update_evaluations(evaluations, max_updates=max_updates)
    if args.dry_run:
        return {
            "mutated": False,
            "requested": [],
            "request_count": 0,
            "selected": [
                {
                    "session_id": item.get("session_id"),
                    "workorder_id": item.get("workorder_id"),
                    "owner_area": item.get("owner_area"),
                    "display_name": item.get("display_name"),
                    "reason": (item.get("semantic_cleanup") or {}).get("reason_ja") or item.get("reason"),
                }
                for item in selected
            ],
            "selected_count": len(selected),
            "skipped": [],
        }

    requested: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for evaluation in selected:
        try:
            result = request_worker_result_update(evaluation, args)
        except SystemExit as exc:
            skipped.append(
                {
                    "session_id": evaluation.get("session_id"),
                    "workorder_id": evaluation.get("workorder_id"),
                    "reason": str(exc),
                }
            )
            continue
        if result.get("mutated"):
            requested.append(result)
        else:
            skipped.append(
                {
                    "session_id": evaluation.get("session_id"),
                    "workorder_id": evaluation.get("workorder_id"),
                    "reason": result.get("reason", "request did not mutate"),
                }
            )
    return {
        "mutated": bool(requested),
        "requested": requested,
        "request_count": len(requested),
        "selected": [
            {
                "session_id": item.get("session_id"),
                "workorder_id": item.get("workorder_id"),
                "owner_area": item.get("owner_area"),
                "display_name": item.get("display_name"),
            }
            for item in selected
        ],
        "selected_count": len(selected),
        "skipped": skipped,
    }


def unavailable_worker_routing_keys(workers: dict[str, Any], *, statuses: set[str] | None = None) -> set[str]:
    """Return lane conflict keys blocked by workers with the given statuses."""

    blocked_statuses = UNAVAILABLE_WORKER_STATUSES if statuses is None else statuses
    keys: set[str] = set()
    for worker in workers.get("workers", []):
        if worker.get("status") not in blocked_statuses or not worker.get("owner_area"):
            continue
        keys.add(worker_routing_key(worker))
        if not worker.get("worker_lane") and not worker.get("conflict_key"):
            owner_area = str(worker.get("owner_area") or "")
            lane_id = DEFAULT_WORKER_LANE_BY_OWNER.get(owner_area)
            lane = WORKER_LANES_BY_ID.get(lane_id or "")
            if lane:
                keys.add(str(lane.get("conflict_key") or lane["id"]))
    return keys


def latest_worker_activity_timestamp(worker: dict[str, Any]) -> str:
    """Return the latest timestamp known for a worker registry record."""

    candidates: list[str] = []
    for key in ("last_dispatch_at", "updated_at", "retired_at", "thread_archived_at"):
        value = str(worker.get(key) or "")
        if value:
            candidates.append(value)
    for dispatch in worker.get("dispatches", []):
        if not isinstance(dispatch, dict):
            continue
        for key in ("runner_finished_at", "finished_at", "dispatched_at"):
            value = str(dispatch.get(key) or "")
            if value:
                candidates.append(value)
    parsed = [(parse_iso_timestamp(value), value) for value in candidates]
    parsed = [(timestamp, value) for timestamp, value in parsed if timestamp]
    if not parsed:
        return ""
    parsed.sort(key=lambda entry: entry[0] or dt.datetime.min.replace(tzinfo=dt.UTC))
    return parsed[-1][1]


def worker_is_stale_read_attention(worker: dict[str, Any], *, max_age_hours: int = READ_STALE_NEEDS_ATTENTION_HOURS) -> bool:
    """Return whether a needs_attention worker is too old to block read-only discovery."""

    if worker.get("status") != "needs_attention":
        return False
    if worker_has_running_dispatch(worker) or worker.get("current_run_id") or worker.get("current_workorder_id"):
        return False
    latest_activity = latest_worker_activity_timestamp(worker)
    age_hours = timestamp_age_hours(latest_activity)
    if age_hours is None:
        return False
    return age_hours >= max_age_hours


def edit_unavailable_worker_routing_keys(workers: dict[str, Any]) -> set[str]:
    """Return conflict keys unavailable for product edits, fixes, release, and integration work."""

    return unavailable_worker_routing_keys(workers, statuses=UNAVAILABLE_WORKER_STATUSES)


def fix_unavailable_worker_routing_keys(workers: dict[str, Any]) -> set[str]:
    """Return conflict keys unavailable for autonomous fix dispatch.

    A waiting or needs-attention worker has no live product writer. It should
    stay visible for the operator, but it should not freeze unrelated safe-fix
    candidates in the same lane when the product worktree itself is clean.
    """

    return unavailable_worker_routing_keys(workers, statuses={"running"})


def read_unavailable_worker_routing_keys(workers: dict[str, Any]) -> set[str]:
    """Return conflict keys unavailable for read-only revalidation and discovery."""

    keys: set[str] = set()
    for worker in workers.get("workers", []):
        status = str(worker.get("status") or "")
        if status not in READ_UNAVAILABLE_WORKER_STATUSES or not worker.get("owner_area"):
            continue
        if worker_is_stale_read_attention(worker):
            continue
        keys.add(worker_routing_key(worker))
        if not worker.get("worker_lane") and not worker.get("conflict_key"):
            owner_area = str(worker.get("owner_area") or "")
            lane_id = DEFAULT_WORKER_LANE_BY_OWNER.get(owner_area)
            lane = WORKER_LANES_BY_ID.get(lane_id or "")
            if lane:
                keys.add(str(lane.get("conflict_key") or lane["id"]))
    return keys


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


def path_within(path: Path, root: Path) -> bool:
    """Return whether path is inside root after resolving symlinks."""

    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def resolve_git_path(cwd: Path, raw_path: str) -> Path:
    """Resolve a git metadata path, which may be relative to cwd."""

    path = Path(raw_path)
    if not path.is_absolute():
        path = cwd / path
    return path.resolve()


def git_metadata_status(cwd: Path) -> dict[str, Any]:
    """Return where a checkout stores git metadata."""

    status: dict[str, Any] = {
        "ok": False,
        "root": workspace_relative(cwd),
        "git_dir": "",
        "git_common_dir": "",
        "toplevel": "",
        "metadata_under_automation": False,
        "metadata_under_product_root": False,
        "metadata_under_canonical": False,
        "reason": "",
    }
    if not cwd.exists():
        status["reason"] = "checkout root missing"
        return status
    completed = subprocess.run(
        ["git", "rev-parse", "--git-dir", "--git-common-dir", "--show-toplevel"],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        status["reason"] = completed.stderr.strip() or completed.stdout.strip() or f"exit status {completed.returncode}"
        return status
    lines = completed.stdout.splitlines()
    if len(lines) < 3:
        status["reason"] = f"unexpected git rev-parse output: {completed.stdout!r}"
        return status
    git_dir = resolve_git_path(cwd, lines[0])
    git_common_dir = resolve_git_path(cwd, lines[1])
    toplevel = resolve_git_path(cwd, lines[2])
    metadata_under_automation = path_within(git_dir, AUTOMATION_ROOT) and path_within(git_common_dir, AUTOMATION_ROOT)
    metadata_under_product_root = path_within(git_dir, cwd) and path_within(git_common_dir, cwd)
    metadata_under_canonical = path_within(git_dir, CANONICAL_PRODUCT_ROOT / ".git") or path_within(git_common_dir, CANONICAL_PRODUCT_ROOT / ".git")
    status.update(
        {
            "ok": True,
            "git_dir": workspace_relative(git_dir),
            "git_common_dir": workspace_relative(git_common_dir),
            "toplevel": workspace_relative(toplevel),
            "metadata_under_automation": metadata_under_automation,
            "metadata_under_product_root": metadata_under_product_root,
            "metadata_under_canonical": metadata_under_canonical,
        }
    )
    return status


def product_git_metadata_blocker(metadata: dict[str, Any]) -> str:
    """Return a blocker message when automation product git metadata is outside automation."""

    if not metadata.get("ok"):
        return f"automation product git metadata unreadable: {metadata.get('reason') or 'unknown error'}"
    if not metadata.get("metadata_under_automation"):
        return (
            "automation product git metadata must live under codex-automation; "
            f"git_dir={metadata.get('git_dir')}, common_dir={metadata.get('git_common_dir')}"
        )
    return ""


def git_status_lines(cwd: Path) -> list[str]:
    """Return porcelain status lines for a git worktree."""

    output = git_text("status", "--porcelain=v1", "--untracked-files=all", cwd=cwd)
    return [line for line in output.splitlines() if line.strip()]


def git_status_entries(cwd: Path) -> list[dict[str, Any]]:
    """Return parsed porcelain status entries for explicit path staging."""

    completed = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        cwd=cwd,
        text=False,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace").strip() or f"exit status {completed.returncode}"
        raise SystemExit(f"git status failed in {workspace_relative(cwd)}: {message}")
    tokens = completed.stdout.split(b"\0")
    entries: list[dict[str, Any]] = []
    index = 0
    while index < len(tokens):
        raw = tokens[index]
        index += 1
        if not raw:
            continue
        text = raw.decode("utf-8", errors="surrogateescape")
        if len(text) < 4:
            raise SystemExit(f"unexpected git status token in {workspace_relative(cwd)}: {text!r}")
        status = text[:2]
        path = text[3:]
        paths = [path]
        if "R" in status or "C" in status:
            if index >= len(tokens) or not tokens[index]:
                raise SystemExit(f"rename/copy status missing source path for {path}")
            old_path = tokens[index].decode("utf-8", errors="surrogateescape")
            index += 1
            paths.append(old_path)
        entries.append({"status": status, "path": path, "paths": paths})
    return entries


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


def git_changed_paths(left_ref: str, right_ref: str, *, cwd: Path) -> list[str]:
    """Return paths changed between two refs."""

    output = git_text("diff", "--name-only", f"{left_ref}..{right_ref}", cwd=cwd)
    return sorted({line.strip() for line in output.splitlines() if line.strip()})


def product_checkout_uses_standalone_git() -> bool:
    """Return whether the automation product checkout owns its git metadata."""

    return bool(git_metadata_status(PRODUCT_ROOT).get("metadata_under_automation"))


def git_fetch_with_retry(args: list[str], *, cwd: Path, description: str, attempts: int = 3) -> subprocess.CompletedProcess[str]:
    """Run git fetch with a short retry for ref-lock races between concurrent workers."""

    last_result: subprocess.CompletedProcess[str] | None = None
    for attempt in range(max(1, attempts)):
        result = git_run(args, cwd=cwd)
        if result.returncode == 0:
            return result
        last_result = result
        message = result.stderr.strip() or result.stdout.strip()
        retryable = "cannot lock ref" in message or "is at" in message and "expected" in message
        if not retryable or attempt == attempts - 1:
            break
        time.sleep(0.25 * (attempt + 1))
    assert last_result is not None
    message = last_result.stderr.strip() or last_result.stdout.strip() or f"exit status {last_result.returncode}"
    raise SystemExit(f"{description}: {message}")


def refresh_product_source_ref(source_branch: str) -> str:
    """Refresh and return the source ref used inside the automation product checkout."""

    if not PRODUCT_ROOT.exists() or not product_checkout_uses_standalone_git():
        return source_branch
    fetch_refspec = f"+refs/heads/{source_branch}:refs/remotes/origin/{source_branch}"
    git_fetch_with_retry(
        ["fetch", "--quiet", "origin", fetch_refspec],
        cwd=PRODUCT_ROOT,
        description=f"failed to fetch canonical {source_branch} into automation product checkout",
    )
    return f"origin/{source_branch}"


def fetch_product_branch_into_canonical() -> str:
    """Fetch automation product commits into canonical checkout and return the fetched ref."""

    integration_ref = "refs/remotes/codex-automation/route2048"
    git_fetch_with_retry(
        [
            "fetch",
            "--quiet",
            str(PRODUCT_ROOT),
            f"+refs/heads/{PRODUCT_WORKTREE_BRANCH}:{integration_ref}",
        ],
        cwd=CANONICAL_PRODUCT_ROOT,
        description="failed to fetch automation product branch into canonical checkout",
    )
    return integration_ref


def dirty_paths_from_entries(entries: list[dict[str, Any]]) -> set[str]:
    """Return every path mentioned by parsed dirty status entries."""

    return {str(path) for entry in entries for path in entry.get("paths", []) if path}


def path_sets_overlap(left_paths: set[str], right_paths: set[str]) -> set[str]:
    """Return path overlaps, including parent/child relationships."""

    overlaps: set[str] = set()
    for left in left_paths:
        for right in right_paths:
            if left == right or left.startswith(f"{right}/") or right.startswith(f"{left}/"):
                overlaps.add(left)
                overlaps.add(right)
    return overlaps


def path_is_dependency_file(path: str) -> bool:
    """Return whether a path is a dependency manifest or lockfile."""

    name = Path(path).name
    return name in AUTO_COMMIT_DEPENDENCY_FILENAMES


def path_is_package_json(path: str) -> bool:
    """Return whether a path is an npm package manifest."""

    return Path(path).name == "package.json"


def path_is_git_ignored(path: str, *, cwd: Path) -> bool:
    """Return whether gitignore rules match a path, even when already tracked."""

    result = git_run(["check-ignore", "--no-index", "--quiet", "--", path], cwd=cwd)
    return result.returncode == 0


def json_object_from_git_head(cwd: Path, path: str) -> dict[str, Any] | None:
    """Read a JSON object from HEAD for a repository path."""

    result = git_run(["show", f"HEAD:{path}"], cwd=cwd)
    if result.returncode != 0:
        return None
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def json_object_from_worktree(cwd: Path, path: str) -> dict[str, Any] | None:
    """Read a JSON object from the worktree."""

    try:
        value = json.loads((cwd / path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def package_json_change_is_scripts_only(entry: dict[str, Any], *, cwd: Path) -> bool:
    """Return whether a package.json diff only changes top-level scripts."""

    status = str(entry["status"])
    if "?" in status or "D" in status or "R" in status or "C" in status:
        return False
    path = str(entry["path"])
    before = json_object_from_git_head(cwd, path)
    after = json_object_from_worktree(cwd, path)
    if before is None or after is None:
        return False
    before_without_safe = {key: value for key, value in before.items() if key not in PACKAGE_JSON_SAFE_AUTOCOMMIT_KEYS}
    after_without_safe = {key: value for key, value in after.items() if key not in PACKAGE_JSON_SAFE_AUTOCOMMIT_KEYS}
    return before_without_safe == after_without_safe


def auto_commit_block_reason(entry: dict[str, Any], *, cwd: Path) -> str | None:
    """Return why a dirty entry must not be committed at all."""

    status = str(entry["status"])
    path_values = [str(path) for path in entry["paths"]]
    if "U" in status or status in {"AA", "DD"}:
        return "conflicted git status"
    for path in path_values:
        normalized = path.lower()
        if path_is_git_ignored(path, cwd=cwd):
            return "ignored/generated path"
        if any(term in normalized for term in AUTO_COMMIT_FORBIDDEN_PATH_TERMS):
            return "secret/runtime-looking path"
    return None


def auto_commit_execution_gate_reason(entry: dict[str, Any], *, cwd: Path) -> str | None:
    """Return the post-commit operation gate carried by a dirty entry."""

    path_values = [str(path) for path in entry["paths"]]
    reasons: list[str] = []
    for path in path_values:
        normalized = path.lower()
        if normalized.startswith(("client/src/app/auth/", "client/src/shared/auth/")):
            reasons.append("auth surface changed; Auth0/provider actions remain gated")
        if normalized.startswith("container/payments/"):
            reasons.append("payments surface changed; billing/provider actions remain gated")
        if normalized.startswith("container/db/") or "/migrations/" in normalized or "/alembic/versions/" in normalized:
            reasons.append("DB migration/schema surface changed; migration execution remains gated")
        if normalized.startswith(("deploy/envs/", "deploy/providers/")):
            reasons.append("deploy/provider surface changed; deploy/provider mutation remains gated")
        if path_is_dependency_file(path):
            if path_is_package_json(path) and package_json_change_is_scripts_only(entry, cwd=cwd):
                continue
            reasons.append("dependency manifest or lockfile changed; dependency install/deploy remains gated")
    if not reasons:
        return None
    return "; ".join(dict.fromkeys(reasons))


def running_product_writer_dispatches(workers: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return running workers that are allowed to edit the shared product worktree."""

    workers_payload = workers if workers is not None else load_workers()
    running: list[dict[str, Any]] = []
    for worker in workers_payload.get("workers", []):
        for dispatch in worker.get("dispatches", []):
            if dispatch.get("runner_status") != "running":
                continue
            if not dispatch.get("allow_product_commit") and not dispatch.get("allow_merge_resolution"):
                continue
            running.append(
                {
                    "display_name": worker.get("display_name") or dispatch.get("display_name") or "",
                    "owner_area": worker.get("owner_area") or dispatch.get("owner_area") or "",
                    "session_id": worker_session_id(worker) or dispatch.get("session_id") or "",
                    "workorder_id": dispatch.get("workorder_id") or "",
                }
            )
    return running


def auto_commit_group_for_path(path: str) -> str:
    """Classify a path into a small auto-commit owner group."""

    if path.startswith("deploy/") or path.startswith(".github/workflows/"):
        return "deploy"
    if path.startswith("client/"):
        return "client"
    if path.startswith(("container/main/", "container/shared/")):
        return "main"
    if path.startswith(("container/session-orchestrator/", "container/session-runtime/")):
        return "runtime"
    if path.startswith(("reports/", "specs/", "tasks/", "reference/")) or Path(path).name in {"README.md", "AGENTS.md"}:
        return "docs"
    if "/tests/" in path or path.startswith(("tests/", "client/tests/")) or Path(path).name.startswith("test_"):
        return "tests"
    return "misc"


def auto_commit_intent_terms_from_text(text: str) -> set[str]:
    """Extract coarse semantic terms for auto-commit change-set grouping."""

    normalized = text.lower().replace("_", " ").replace("-", " ")
    tokens = {
        token
        for token in re.findall(r"[a-z0-9]+", normalized)
        if len(token) >= 3 and token not in AUTO_COMMIT_INTENT_STOPWORDS
    }
    relevant = {token for token in tokens if token in AUTO_COMMIT_STRONG_INTENT_TERMS}
    if {"llm", "accounting", "outbox"}.issubset(tokens):
        relevant.add("llm-accounting-outbox")
    if {"native", "shell"}.issubset(tokens) or {"tauri", "android"}.issubset(tokens) or {"tauri", "ios"}.issubset(tokens):
        relevant.add("native-shell")
    if {"deploy", "inventory"}.issubset(tokens):
        relevant.add("deploy-inventory")
    if {"shared", "engine"}.issubset(tokens):
        relevant.add("shared-engine")
    return relevant


def auto_commit_entry_text(entry: dict[str, Any], *, cwd: Path, block_reason: str | None) -> str:
    """Return bounded non-secret text used only for local change-set classification."""

    path_values = [str(path) for path in entry.get("paths", []) if path]
    text_parts = list(path_values)
    if block_reason == "secret/runtime-looking path":
        return "\n".join(text_parts)
    cached_diff_result = git_run(["diff", "--cached", "--", *path_values], cwd=cwd) if path_values else None
    if cached_diff_result and cached_diff_result.returncode == 0 and cached_diff_result.stdout:
        text_parts.append(cached_diff_result.stdout[:AUTO_COMMIT_INTENT_TEXT_LIMIT])
    diff_result = git_run(["diff", "--", *path_values], cwd=cwd) if path_values else None
    if diff_result and diff_result.returncode == 0 and diff_result.stdout:
        text_parts.append(diff_result.stdout[:AUTO_COMMIT_INTENT_TEXT_LIMIT])
    status = str(entry.get("status") or "")
    if "?" in status:
        for path in path_values:
            candidate = cwd / path
            try:
                if candidate.is_file() and candidate.stat().st_size <= AUTO_COMMIT_INTENT_TEXT_LIMIT:
                    text_parts.append(candidate.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
    return "\n".join(text_parts)


def auto_commit_change_set_payload(entry: dict[str, Any], *, cwd: Path) -> dict[str, Any]:
    """Build the internal payload used to group dirty paths by intent."""

    owner_group = auto_commit_group_for_path(str(entry["path"]))
    reason = auto_commit_block_reason(entry, cwd=cwd)
    execution_gate_reason = auto_commit_execution_gate_reason(entry, cwd=cwd)
    text = auto_commit_entry_text(entry, cwd=cwd, block_reason=reason)
    intent_terms = auto_commit_intent_terms_from_text(text)
    return {
        "status": entry["status"],
        "path": entry["path"],
        "paths": entry["paths"],
        "owner_group": owner_group,
        "intent_terms": sorted(intent_terms),
        "reason": reason,
        "execution_gate_reason": execution_gate_reason,
    }


def auto_commit_payloads_related(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Return whether two dirty entries appear to belong to the same change-set."""

    left_terms = set(left.get("intent_terms") or [])
    right_terms = set(right.get("intent_terms") or [])
    shared = left_terms & right_terms
    if not shared:
        return False
    compound_shared = {term for term in shared if "-" in term}
    if compound_shared:
        return True
    narrow_shared = shared & AUTO_COMMIT_NARROW_INTENT_TERMS
    if left.get("owner_group") == right.get("owner_group") and left.get("owner_group") not in {"docs", "misc", "tests"}:
        return bool(narrow_shared)
    if narrow_shared & AUTO_COMMIT_CROSS_OWNER_SINGLE_INTENT_TERMS:
        return True
    return len(narrow_shared) >= 2


def auto_commit_change_set_name(payloads: list[dict[str, Any]]) -> str:
    """Return a stable human-readable group name for an inferred change-set."""

    owner_order = ["auth", "payments", "deploy", "main", "runtime", "client", "docs", "tests", "misc"]
    owners = {str(payload.get("owner_group") or "misc") for payload in payloads}
    owner = next((candidate for candidate in owner_order if candidate in owners), sorted(owners)[0] if owners else "misc")
    term_counts: dict[str, int] = {}
    for payload in payloads:
        for term in payload.get("intent_terms") or []:
            if term in AUTO_COMMIT_INTENT_STOPWORDS:
                continue
            term_counts[term] = term_counts.get(term, 0) + 1
    compound_terms = {term for term in term_counts if "-" in term}
    for term in AUTO_COMMIT_COMPOUND_INTENT_PRIORITY:
        if term in compound_terms:
            return f"{owner}/{term}"
    if compound_terms:
        return f"{owner}/{sorted(compound_terms)[0]}"
    strong_terms = [
        term
        for term, _count in sorted(term_counts.items(), key=lambda item: (-item[1], item[0]))
        if term in AUTO_COMMIT_STRONG_INTENT_TERMS or "-" in term
    ]
    if strong_terms:
        suffix = "-".join(strong_terms[:3])
        return f"{owner}/{suffix}"
    return owner


def auto_commit_public_payload(payload: dict[str, Any], *, group: str) -> dict[str, Any]:
    """Return the JSON-safe public view of one dirty entry classification."""

    public_payload = {
        "status": payload["status"],
        "path": payload["path"],
        "paths": payload["paths"],
        "group": group,
        "owner_group": payload.get("owner_group") or "misc",
        "change_set_terms": payload.get("intent_terms") or [],
    }
    if payload.get("execution_gate_reason"):
        public_payload["execution_gate_reason"] = payload["execution_gate_reason"]
    return public_payload


def auto_commit_block_priority(reason: str | None) -> int:
    """Return deterministic ordering for blocked anchors."""

    if reason == "DB migration path":
        return 0
    if reason == "dependency manifest or lockfile":
        return 1
    if reason == "ignored/generated path":
        return 2
    if reason == "approval-gated path":
        return 3
    if reason == "secret/runtime-looking path":
        return 4
    return 5


def dirty_commit_status_for(cwd: Path, *, root_field: str, root_label: str, required_branch: str | None = None) -> dict[str, Any]:
    """Classify dirty files for autonomous preflight commits in one worktree."""

    status: dict[str, Any] = {
        "ok": True,
        root_field: workspace_relative(cwd),
        "repo_root": workspace_relative(cwd),
        "root_label": root_label,
        "required_branch": required_branch or "",
        "current_branch": "",
        "current_head": "",
        "dirty_entries": [],
        "dirty_files": [],
        "committable_groups": {},
        "blocked_entries": [],
        "execution_gated_entries": [],
        "committable": False,
        "blocked": False,
    }
    if not cwd.exists():
        status["ok"] = False
        status["blocked"] = True
        status["blocked_entries"].append({"path": workspace_relative(cwd), "reason": f"{root_label} missing"})
        return status

    current_branch = git_branch(cwd)
    current_head = git_rev("HEAD", cwd=cwd)
    entries = git_status_entries(cwd)
    groups: dict[str, list[dict[str, Any]]] = {}
    blocked: list[dict[str, Any]] = []
    if required_branch and current_branch != required_branch:
        blocked.append(
            {
                "status": "",
                "path": ".",
                "paths": ["."],
                "reason": f"{root_label} auto-commit requires branch {required_branch}, got {current_branch or '(detached)'}",
            }
        )
    payloads = [auto_commit_change_set_payload(entry, cwd=cwd) for entry in entries]
    assigned_indexes: set[int] = set()
    execution_gated: list[dict[str, Any]] = []
    blocked_anchor_indexes = sorted(
        [index for index, payload in enumerate(payloads) if payload.get("reason")],
        key=lambda index: (auto_commit_block_priority(str(payloads[index].get("reason") or "")), index),
    )
    for anchor_index in blocked_anchor_indexes:
        if anchor_index in assigned_indexes:
            continue
        anchor = payloads[anchor_index]
        component_indexes = [
            index
            for index, payload in enumerate(payloads)
            if index not in assigned_indexes and (index == anchor_index or auto_commit_payloads_related(anchor, payload))
        ]
        group = auto_commit_change_set_name([anchor])
        for index in component_indexes:
            payload = payloads[index]
            public_payload = auto_commit_public_payload(payload, group=group)
            reason = str(payload.get("reason") or "same change-set has blocked entries")
            blocked.append({**public_payload, "reason": reason})
            assigned_indexes.add(index)
    for index, payload in enumerate(payloads):
        if index in assigned_indexes:
            continue
        group = auto_commit_change_set_name([payload])
        public_payload = auto_commit_public_payload(payload, group=group)
        groups.setdefault(group, []).append(public_payload)
        if public_payload.get("execution_gate_reason"):
            execution_gated.append(public_payload)

    status.update(
        {
            "current_branch": current_branch,
            "current_head": current_head,
            "dirty_entries": entries,
            "dirty_files": [entry["path"] for entry in entries],
            "committable_groups": groups,
            "blocked_entries": blocked,
            "execution_gated_entries": execution_gated,
            "committable": any(groups.values()) and not any(entry.get("path") == "." for entry in blocked),
            "blocked": bool(blocked),
        }
    )
    return status


def auto_commit_status() -> dict[str, Any]:
    """Classify canonical checkout dirty files for autonomous preflight commits."""

    return dirty_commit_status_for(
        CANONICAL_PRODUCT_ROOT,
        root_field="canonical_product_root",
        root_label="canonical checkout",
        required_branch="develop",
    )


def product_worktree_auto_commit_status() -> dict[str, Any]:
    """Classify automation product worktree dirty files for autonomous commits."""

    status = dirty_commit_status_for(
        PRODUCT_ROOT,
        root_field="product_root",
        root_label="automation product worktree",
        required_branch=PRODUCT_WORKTREE_BRANCH,
    )
    metadata = git_metadata_status(PRODUCT_ROOT)
    status["git_metadata"] = metadata
    metadata_blocker = product_git_metadata_blocker(metadata)
    if metadata_blocker:
        status["blocked_entries"] = [
            *status.get("blocked_entries", []),
            {
                "status": "",
                "path": ".",
                "paths": ["."],
                "reason": metadata_blocker,
            },
        ]
        status["committable"] = False
        status["blocked"] = True
    running_writers = running_product_writer_dispatches()
    if running_writers and status.get("dirty_entries"):
        status["blocked_entries"] = [
            *status.get("blocked_entries", []),
            {
                "status": "",
                "path": ".",
                "paths": ["."],
                "reason": "running product edit worker still owns the shared worktree",
                "running_writers": running_writers,
            },
        ]
        status["blocked"] = True
        status["committable"] = False
        status["commit_window_blocked"] = True
        status["running_product_writers"] = running_writers
    return status


def product_worktree_dirty_approval_candidates(status: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return approval-package candidates for blocked automation product dirty groups."""

    status = product_worktree_auto_commit_status() if status is None else status
    if status.get("commit_window_blocked"):
        return []
    blocked_entries = [entry for entry in status.get("blocked_entries") or [] if entry.get("path") != "."]
    if not blocked_entries:
        return []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for entry in blocked_entries:
        group = str(entry.get("group") or auto_commit_change_set_name([entry]) or "misc").strip() or "misc"
        grouped.setdefault(group, []).append(entry)

    candidates: list[dict[str, Any]] = []
    for group, entries in sorted(grouped.items()):
        paths = sorted({str(path) for entry in entries for path in entry.get("paths", []) if path})
        if not paths:
            continue
        reasons = sorted({str(entry.get("reason") or "") for entry in entries if entry.get("reason")})
        owner_group = str(entries[0].get("owner_group") or group.split("/", 1)[0] or "misc")
        candidate = {
            "changed_files": paths,
            "decision_surface": "control_plane",
            "dispatch_owner_area": normalized_owner_area(owner_group),
            "id": f"product-dirty-{compact_digest(group + '|' + '|'.join(paths))}",
            "kind": PRODUCT_DIRTY_PACKAGE_ITEM_KIND,
            "needs_user": True,
            "next_action": "ask_user",
            "priority": "P0",
            "queue_status": "not_queued",
            "recommendation": "approval_required",
            "result_status": "approval_required",
            "risk": "high" if any(reason in {"DB migration path", "secret/runtime-looking path", "approval-gated path", "dependency manifest or lockfile"} for reason in reasons) else "medium",
            "source_dirty_group": group,
            "source_dirty_paths": paths,
            "source_path": workspace_relative(PRODUCT_ROOT),
            "status": "approval_required",
            "summary": (
                f"automation product worktree has {len(paths)} uncommitted paths in `{group}`. "
                f"Blocked reasons: {', '.join(reasons) or 'same change-set has blocked entries'}. "
                "A worker should classify these paths, commit only approved/safe paths with explicit pathspecs, and leave anything outside scope blocked."
            ),
            "title": f"Product worktree dirty group: {group}",
        }
        enrich_item_worker_routing(candidate)
        candidate["display_name"] = display_name_for_item(candidate)
        candidates.append(candidate)
    return candidates


def git_run(argv: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run git without shell expansion."""

    return subprocess.run(["git", *argv], cwd=cwd, text=True, capture_output=True, check=False)


def ensure_no_secret_like_staged_diff(paths: list[str], *, cwd: Path) -> None:
    """Fail fast when staged selected paths look like they contain secrets."""

    diff = git_run(["diff", "--cached", "--", *paths], cwd=cwd)
    if diff.returncode != 0:
        message = diff.stderr.strip() or diff.stdout.strip() or f"exit status {diff.returncode}"
        raise SystemExit(f"git diff --cached failed before auto-commit: {message}")
    for line in diff.stdout.splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        for pattern in AUTO_COMMIT_SECRET_VALUE_PATTERNS:
            if pattern.search(line):
                raise SystemExit(f"auto-commit secret scan blocked selected paths on pattern {pattern.pattern!r}")
        sensitive_key = sensitive_env_assignment_key(line)
        if sensitive_key:
            raise SystemExit(f"auto-commit secret scan blocked selected paths on sensitive assignment to {sensitive_key!r}")


def sensitive_env_assignment_key(diff_added_line: str) -> str:
    """Return a sensitive env key only when the added line assigns a value to it."""

    line = diff_added_line[1:] if diff_added_line.startswith("+") else diff_added_line
    for pattern in AUTO_COMMIT_SENSITIVE_ENV_KEY_PATTERNS:
        match = pattern.search(line)
        if not match:
            continue
        key = match.group(0)
        after_key = line[match.end() :]
        before_key = line[: match.start()]
        if re.match(r"\s*(?:=|:|=>)", after_key):
            return key
        if re.search(r"['\"]\s*(?:=|:|=>)", after_key):
            return key
        if re.search(r"(?:^|\b)export\s+$", before_key):
            return key
    return ""


def unstage_auto_commit_paths(paths: list[str], *, cwd: Path) -> str:
    """Return selected auto-commit paths to the working tree after a group failure."""

    if not paths:
        return ""
    result = git_run(["reset", "-q", "HEAD", "--", *paths], cwd=cwd)
    return result.stderr.strip() or result.stdout.strip()


def diff_check_eof_blank_paths(output: str, paths: list[str]) -> list[str]:
    """Return selected paths that only need extra EOF blank lines removed."""

    selected = set(paths)
    matched: list[str] = []
    for line in output.splitlines():
        match = re.match(r"^(.*?):\d+: new blank line at EOF\.$", line.strip())
        if not match:
            continue
        path = match.group(1)
        if path in selected and path not in matched:
            matched.append(path)
    return matched


def diff_check_trailing_whitespace_paths(output: str, paths: list[str]) -> list[str]:
    """Return selected paths that have deterministic trailing whitespace failures."""

    selected = set(paths)
    matched: list[str] = []
    for line in output.splitlines():
        match = re.match(r"^(.*?):\d+: trailing whitespace\.$", line.strip())
        if not match:
            continue
        path = match.group(1)
        if path in selected and path not in matched:
            matched.append(path)
    return matched


def strip_extra_eof_blank_lines(path: Path) -> bool:
    """Remove extra blank lines at EOF from a text file, preserving one final newline."""

    try:
        raw = path.read_bytes()
    except OSError:
        return False
    if not raw or b"\x00" in raw:
        return False
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    fixed = re.sub(r"(\r?\n)[ \t]*(\r?\n)+\Z", r"\1", text)
    if fixed == text:
        return False
    path.write_text(fixed, encoding="utf-8")
    return True


def strip_trailing_whitespace(path: Path) -> bool:
    """Remove trailing spaces and tabs from a UTF-8 text file."""

    try:
        raw = path.read_bytes()
    except OSError:
        return False
    if not raw or b"\x00" in raw:
        return False
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    fixed = re.sub(r"[ \t]+(\r?\n)", r"\1", text)
    fixed = re.sub(r"[ \t]+\Z", "", fixed)
    if fixed == text:
        return False
    path.write_text(fixed, encoding="utf-8")
    return True


def auto_fix_diff_check(paths: list[str], *, cwd: Path, output: str) -> list[str]:
    """Apply deterministic whitespace fixes for selected auto-commit paths."""

    fixed: list[str] = []
    for relative_path in diff_check_eof_blank_paths(output, paths):
        if strip_extra_eof_blank_lines(cwd / relative_path):
            fixed.append(relative_path)
    for relative_path in diff_check_trailing_whitespace_paths(output, paths):
        if strip_trailing_whitespace(cwd / relative_path) and relative_path not in fixed:
            fixed.append(relative_path)
    if fixed:
        git_run(["add", "-A", "--", *fixed], cwd=cwd)
    return fixed


def auto_commit_message(group: str, report_path_value: str, *, root_label: str) -> str:
    """Return an autonomous product commit message for one owner group."""

    scope = re.sub(r"[^a-z0-9-]+", "-", group.lower()).strip("-") or "misc"
    return "\n\n".join(
        [
            f"chore({scope}): auto-commit route2048 {group} changes",
            f"Goal: Capture safe {group} changes from the {root_label} before autonomous integration.",
            "Tests: Not run by auto-commit lane; downstream worker/release gates verify before deploy.",
            f"State: {report_path_value}",
        ]
    )


def auto_commit_group_count(status: dict[str, Any]) -> int:
    """Return how many non-empty auto-commit groups are currently commit candidates."""

    groups = status.get("committable_groups") or {}
    if not isinstance(groups, dict):
        return 0
    return len([entries for entries in groups.values() if entries])


def execute_auto_commit_for(status: dict[str, Any], report_path_value: str, *, cwd: Path, root_label: str, required_branch: str) -> dict[str, Any]:
    """Commit committable dirty groups with explicit pathspecs."""

    groups = status.get("committable_groups") or {}
    if not isinstance(groups, dict) or not any(groups.values()):
        raise SystemExit("auto-commit has no committable groups")
    if str(status.get("current_branch") or "") != required_branch:
        raise SystemExit(f"auto-commit for {root_label} requires branch {required_branch}")

    commits: list[dict[str, Any]] = []
    skipped_groups: list[dict[str, Any]] = []
    for group in sorted(groups):
        entries = groups[group]
        paths = sorted({path for entry in entries for path in entry.get("paths", []) if path})
        if not paths:
            continue
        add_result = git_run(["add", "-A", "--", *paths], cwd=cwd)
        if add_result.returncode != 0:
            message = add_result.stderr.strip() or add_result.stdout.strip() or f"exit status {add_result.returncode}"
            unstage_auto_commit_paths(paths, cwd=cwd)
            skipped_groups.append({"group": group, "paths": paths, "reason": "git add failed", "message": message})
            continue
        check_result = git_run(["diff", "--cached", "--check", "--", *paths], cwd=cwd)
        if check_result.returncode != 0:
            message = check_result.stderr.strip() or check_result.stdout.strip() or f"exit status {check_result.returncode}"
            fixed_paths = auto_fix_diff_check(paths, cwd=cwd, output=message)
            if fixed_paths:
                check_result = git_run(["diff", "--cached", "--check", "--", *paths], cwd=cwd)
                message = check_result.stderr.strip() or check_result.stdout.strip() or f"exit status {check_result.returncode}"
            if check_result.returncode != 0:
                unstage_auto_commit_paths(paths, cwd=cwd)
                skipped_groups.append(
                    {
                        "group": group,
                        "paths": paths,
                        "reason": "git diff --check failed",
                        "message": message,
                        "auto_fixed_paths": fixed_paths,
                    }
                )
                continue
        try:
            ensure_no_secret_like_staged_diff(paths, cwd=cwd)
        except SystemExit as exc:
            unstage_auto_commit_paths(paths, cwd=cwd)
            skipped_groups.append({"group": group, "paths": paths, "reason": "secret scan failed", "message": str(exc)})
            continue
        commit_result = git_run(["commit", "--only", "-m", auto_commit_message(group, report_path_value, root_label=root_label), "--", *paths], cwd=cwd)
        if commit_result.returncode != 0:
            message = commit_result.stderr.strip() or commit_result.stdout.strip() or f"exit status {commit_result.returncode}"
            unstage_auto_commit_paths(paths, cwd=cwd)
            skipped_groups.append({"group": group, "paths": paths, "reason": "git commit failed", "message": message})
            continue
        commit_sha = git_rev("HEAD", cwd=cwd)
        commits.append(
            {
                "group": group,
                "commit": commit_sha,
                "paths": paths,
                "summary": commit_result.stdout.strip(),
            }
        )
    return {
        "ok": True,
        "commits": commits,
        "skipped_groups": skipped_groups,
        "after": dirty_commit_status_for(
            cwd,
            root_field="canonical_product_root" if status.get("canonical_product_root") else "product_root" if status.get("product_root") else "repo_root",
            root_label=root_label,
            required_branch=required_branch,
        ),
    }


def execute_auto_commit(status: dict[str, Any], report_path_value: str) -> dict[str, Any]:
    """Commit committable canonical checkout groups with explicit pathspecs."""

    return execute_auto_commit_for(
        status,
        report_path_value,
        cwd=CANONICAL_PRODUCT_ROOT,
        root_label="canonical checkout",
        required_branch="develop",
    )


def execute_product_worktree_auto_commit(status: dict[str, Any], report_path_value: str) -> dict[str, Any]:
    """Commit committable automation product worktree groups with explicit pathspecs."""

    return execute_auto_commit_for(
        status,
        report_path_value,
        cwd=PRODUCT_ROOT,
        root_label="automation product worktree",
        required_branch=PRODUCT_WORKTREE_BRANCH,
    )


def record_auto_commit(action: str, status: dict[str, Any], result: dict[str, Any] | None = None) -> None:
    """Persist the latest canonical checkout auto-commit state."""

    state = read_json(STATE_PATH) if STATE_PATH.exists() else {}
    if not isinstance(state, dict):
        raise SystemExit("state.json must be a JSON object")
    timestamp = now_iso()
    state["canonical_auto_commit"] = {
        "action": action,
        "at": timestamp,
        "current_branch": status.get("current_branch"),
        "current_head": status.get("current_head"),
        "dirty_count": len(status.get("dirty_files") or []),
        "committable_groups": sorted((status.get("committable_groups") or {}).keys()),
        "blocked_count": len(status.get("blocked_entries") or []),
        "commits": (result or {}).get("commits", []),
        "skipped_groups": (result or {}).get("skipped_groups", []),
    }
    state["last_canonical_auto_commit_at"] = timestamp
    state["updated_at"] = timestamp
    write_json(STATE_PATH, state)


def record_product_worktree_auto_commit(action: str, status: dict[str, Any], result: dict[str, Any] | None = None) -> None:
    """Persist the latest automation product worktree auto-commit state."""

    state = read_json(STATE_PATH) if STATE_PATH.exists() else {}
    if not isinstance(state, dict):
        raise SystemExit("state.json must be a JSON object")
    timestamp = now_iso()
    state["product_worktree_auto_commit"] = {
        "action": action,
        "at": timestamp,
        "current_branch": status.get("current_branch"),
        "current_head": status.get("current_head"),
        "dirty_count": len(status.get("dirty_files") or []),
        "committable_groups": sorted((status.get("committable_groups") or {}).keys()),
        "blocked_count": len(status.get("blocked_entries") or []),
        "commits": (result or {}).get("commits", []),
        "skipped_groups": (result or {}).get("skipped_groups", []),
    }
    state["last_product_worktree_auto_commit_at"] = timestamp
    state["updated_at"] = timestamp
    write_json(STATE_PATH, state)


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


def product_worktree_control_blockers(status: dict[str, Any]) -> list[str]:
    """Return product-worktree blockers that must stop sync/integration scheduling."""

    blockers = [str(blocker) for blocker in status.get("blockers", []) if blocker]
    if not blockers:
        return []
    if int(status.get("source_ahead") or 0) > 0 or int(status.get("product_ahead") or 0) > 0:
        return blockers
    return [blocker for blocker in blockers if blocker not in PRODUCT_WORKTREE_RELEASE_NON_BLOCKING_BLOCKERS]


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
        "integration_candidate": False,
        "integration_blocked": False,
    }
    if not CANONICAL_PRODUCT_ROOT.exists():
        status["blocked"] = True
        status["blockers"].append(f"canonical product root missing: {workspace_relative(CANONICAL_PRODUCT_ROOT)}")
        return status
    if not PRODUCT_ROOT.exists():
        status["blocked"] = True
        status["blockers"].append(f"automation product worktree missing: {workspace_relative(PRODUCT_ROOT)}")
        return status

    product_git_metadata = git_metadata_status(PRODUCT_ROOT)
    product_source_ref = refresh_product_source_ref(source_branch)
    canonical_branch = git_branch(CANONICAL_PRODUCT_ROOT)
    canonical_dirty_entries = git_status_entries(CANONICAL_PRODUCT_ROOT)
    canonical_dirty = git_status_lines(CANONICAL_PRODUCT_ROOT)
    canonical_head = git_rev("HEAD", cwd=CANONICAL_PRODUCT_ROOT)
    canonical_source_head = git_rev(source_branch, cwd=CANONICAL_PRODUCT_ROOT)
    product_branch = git_branch(PRODUCT_ROOT)
    product_dirty_entries = git_status_entries(PRODUCT_ROOT)
    product_dirty = git_status_lines(PRODUCT_ROOT)
    product_head = git_rev("HEAD", cwd=PRODUCT_ROOT)
    product_source_head = git_rev(product_source_ref, cwd=PRODUCT_ROOT)
    product_ahead, source_ahead = git_left_right("HEAD", product_source_ref, cwd=PRODUCT_ROOT)
    integration_paths = set(git_changed_paths(product_source_ref, "HEAD", cwd=PRODUCT_ROOT)) if product_ahead > 0 else set()
    canonical_dirty_paths = dirty_paths_from_entries(canonical_dirty_entries)
    product_dirty_paths = dirty_paths_from_entries(product_dirty_entries)
    canonical_dirty_overlap = path_sets_overlap(canonical_dirty_paths, integration_paths)
    integration_dirty_overlap = path_sets_overlap(product_dirty_paths, integration_paths)
    integration_blockers: list[str] = []

    status.update(
        {
            "canonical_branch": canonical_branch,
            "canonical_dirty_files": canonical_dirty,
            "canonical_head": canonical_head,
            "canonical_source_head": canonical_source_head,
            "product_git_metadata": product_git_metadata,
            "product_branch": product_branch,
            "product_dirty_files": product_dirty,
            "product_head": product_head,
            "product_source_ref": product_source_ref,
            "product_source_head": product_source_head,
            "product_ahead": product_ahead,
            "source_ahead": source_ahead,
            "canonical_dirty_overlap": sorted(canonical_dirty_overlap),
            "integration_dirty_overlap": sorted(integration_dirty_overlap),
            "integration_paths": sorted(integration_paths),
        }
    )
    if product_branch != PRODUCT_WORKTREE_BRANCH:
        status["blockers"].append(f"automation product worktree must be on {PRODUCT_WORKTREE_BRANCH}, got {product_branch or '(detached)'}")
        integration_blockers.append(f"automation product worktree must be on {PRODUCT_WORKTREE_BRANCH}, got {product_branch or '(detached)'}")
    metadata_blocker = product_git_metadata_blocker(product_git_metadata)
    if metadata_blocker:
        status["blockers"].append(metadata_blocker)
        integration_blockers.append(metadata_blocker)
    if product_dirty:
        status["blockers"].append(PRODUCT_WORKTREE_DIRTY_ONLY_BLOCKER)
    if canonical_source_head != product_source_head:
        status["blockers"].append(f"{source_branch} resolves differently between canonical checkout and automation worktree")
        integration_blockers.append(f"{source_branch} resolves differently between canonical checkout and automation worktree")
    if product_dirty and source_ahead > 0:
        integration_blockers.append("automation product worktree has uncommitted changes while rebase is required")
    if canonical_dirty_overlap:
        preview = ", ".join(sorted(canonical_dirty_overlap)[:12])
        integration_blockers.append(f"canonical checkout dirty files overlap committed integration paths: {preview}")
    if integration_dirty_overlap:
        preview = ", ".join(sorted(integration_dirty_overlap)[:12])
        integration_blockers.append(f"automation product dirty files overlap committed integration paths: {preview}")

    status["candidate"] = bool(source_ahead > 0)
    status["blocked"] = bool(status["blockers"])
    control_blockers = product_worktree_control_blockers(status)
    status["control_blockers"] = control_blockers
    status["release_non_blocking_blockers"] = [
        blocker for blocker in status["blockers"] if blocker not in set(control_blockers)
    ]
    status["release_lane_can_continue"] = bool(status["blocked"] and not control_blockers)
    status["integration_blockers"] = integration_blockers
    status["integration_candidate"] = bool(product_ahead > 0 and not integration_blockers)
    status["integration_blocked"] = bool(product_ahead > 0 and integration_blockers)
    status["syncable"] = bool(status["candidate"] and product_ahead == 0 and not status["blocked"])
    status["up_to_date"] = bool(product_head == canonical_source_head and not status["blocked"])
    status["needs_attention"] = bool(status["candidate"] or status["blocked"] or status["integration_candidate"])
    return status


def product_sync_action(status: dict[str, Any]) -> str | None:
    """Choose the control-plane action for a product worktree status."""

    if status.get("integration_candidate"):
        return "product_worktree_integrate"
    if status.get("integration_blocked"):
        return "product_worktree_merge_resolution"
    if status.get("syncable"):
        return "product_worktree_sync"
    control_blockers = status.get("control_blockers")
    if control_blockers is None:
        control_blockers = product_worktree_control_blockers(status)
    if status.get("blocked") and status.get("needs_attention") and control_blockers:
        return "product_worktree_sync_blocked"
    return None


def product_sync_item(status: dict[str, Any], action: str) -> dict[str, Any]:
    """Create a report/notification item for product worktree sync state."""

    source_head = str(status.get("canonical_source_head") or status.get("product_source_head") or "unknown")
    blocker_payload = {
        "blockers": status.get("blockers", []),
        "integration_blockers": status.get("integration_blockers", []),
        "canonical_dirty_overlap": status.get("canonical_dirty_overlap", []),
        "integration_dirty_overlap": status.get("integration_dirty_overlap", []),
    }
    blocker_digest = compact_digest(json.dumps(blocker_payload, ensure_ascii=False, sort_keys=True))
    product_head = str(status.get("product_head") or "unknown")
    suffix = product_head[:12] if action == "product_worktree_integrate" else source_head[:12] if action in {"product_worktree_sync", "product_worktree_current"} else blocker_digest
    state = "pending" if action in {"product_worktree_sync", "product_worktree_integrate", "product_worktree_merge_resolution"} else "current" if action == "product_worktree_current" else "blocked"
    if action == "product_worktree_integrate":
        title = f"Integrate automation product commits into {status.get('source_branch', 'develop')} {product_head[:12]}"
    elif action == "product_worktree_sync":
        title = f"Sync automation product worktree to {status.get('source_branch', 'develop')} {source_head[:12]}"
    elif action == "product_worktree_current":
        title = f"Automation product worktree refs are current at {source_head[:12]}"
    elif action == "product_worktree_merge_resolution":
        title = f"Resolve automation worktree integration conflict for {status.get('source_branch', 'develop')} {product_head[:12]}"
    else:
        title = "Automation product worktree sync is blocked"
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
        "canonical_dirty_overlap": status.get("canonical_dirty_overlap", []),
        "control_blockers": status.get("control_blockers", []),
        "integration_blockers": status.get("integration_blockers", []),
        "integration_dirty_overlap": status.get("integration_dirty_overlap", []),
        "integration_paths": status.get("integration_paths", []),
        "product_dirty_files": status.get("product_dirty_files", []),
        "release_lane_can_continue": status.get("release_lane_can_continue", False),
        "release_non_blocking_blockers": status.get("release_non_blocking_blockers", []),
    }


def merge_resolution_item_id(status: dict[str, Any], extra_blockers: list[str] | None = None) -> str:
    """Return a stable queue id for a product worktree merge-resolution need."""

    payload = {
        "source_branch": status.get("source_branch"),
        "canonical_source_head": status.get("canonical_source_head"),
        "product_head": status.get("product_head"),
        "integration_paths": status.get("integration_paths", []),
        "canonical_dirty_overlap": status.get("canonical_dirty_overlap", []),
        "integration_dirty_overlap": status.get("integration_dirty_overlap", []),
        "integration_blockers": [*list(status.get("integration_blockers") or []), *(extra_blockers or [])],
    }
    return f"merge-resolution-{compact_digest(json.dumps(payload, ensure_ascii=False, sort_keys=True))}"


def queue_item_from_merge_resolution_status(status: dict[str, Any], extra_blockers: list[str] | None = None) -> dict[str, Any]:
    """Create a worker queue item for resolving dirty/integration path conflicts."""

    timestamp = now_iso()
    item = product_sync_item(status, "product_worktree_merge_resolution")
    blockers = [*list(item.get("integration_blockers") or []), *list(item.get("blockers") or []), *(extra_blockers or [])]
    item.update(
        {
            "attempts": 0,
            "blockers": blockers,
            "created_at": timestamp,
            "dispatch_owner_area": "git",
            "dispatch_worker_lane": "git-merge-resolution",
            "id": merge_resolution_item_id(status, extra_blockers),
            "kind": MERGE_RESOLUTION_KIND,
            "owner_area": "git",
            "priority": "P2",
            "risk": "medium",
            "severity": "medium",
            "status": "pending",
            "summary": "Resolve overlapping canonical dirty files or product worktree integration conflicts before develop integration.",
            "updated_at": timestamp,
        }
    )
    enrich_item_worker_routing(item)
    item["display_name"] = display_name_for_item(item)
    return item


def queue_item_is_open_merge_resolution(item: dict[str, Any]) -> bool:
    """Return whether an existing merge-resolution queue item is still active."""

    if item.get("kind") != MERGE_RESOLUTION_KIND:
        return False
    return item.get("status") in {"pending", "dispatched", "result_requested", "needs_user", "reviewed", "commit_ready"}


def matching_merge_resolution_item(queue: list[dict[str, Any]], item_id: str) -> dict[str, Any] | None:
    """Return an existing merge-resolution item for this conflict fingerprint."""

    for item in queue:
        if item.get("id") == item_id and item.get("kind") == MERGE_RESOLUTION_KIND:
            return item
    return None


def pending_merge_resolution_queue_item(queue: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the oldest pending merge-resolution workorder."""

    for item in queue:
        if item.get("kind") == MERGE_RESOLUTION_KIND and item.get("status") == "pending":
            return item
    return None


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
    product_source_ref = str(status.get("product_source_ref") or refresh_product_source_ref(source_branch))
    merge_output = git_text("merge", "--ff-only", product_source_ref, cwd=PRODUCT_ROOT)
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


def execute_product_worktree_integration(status: dict[str, Any]) -> dict[str, Any]:
    """Integrate committed automation product worktree changes into canonical develop."""

    if not status.get("integration_candidate"):
        raise SystemExit("product worktree has no integration candidate")
    if status.get("integration_blockers"):
        raise SystemExit("; ".join(str(blocker) for blocker in status.get("integration_blockers", [])))
    if git_branch(CANONICAL_PRODUCT_ROOT) != str(status["source_branch"]):
        raise SystemExit("product worktree integration currently requires the canonical checkout on develop")

    source_branch = str(status["source_branch"])
    product_source_ref = str(status.get("product_source_ref") or refresh_product_source_ref(source_branch))
    before_source_head = str(status["canonical_source_head"])
    before_product_head = str(status["product_head"])
    rebase_output = ""
    if int(status.get("source_ahead") or 0) > 0:
        rebase_result = git_run(["rebase", product_source_ref], cwd=PRODUCT_ROOT)
        if rebase_result.returncode != 0:
            git_run(["rebase", "--abort"], cwd=PRODUCT_ROOT)
            message = rebase_result.stderr.strip() or rebase_result.stdout.strip() or f"exit status {rebase_result.returncode}"
            raise SystemExit(f"product worktree rebase conflict; human-approved conflict resolution is required: {message}")
        rebase_output = rebase_result.stdout.strip()

    integration_paths = set(git_changed_paths(product_source_ref, "HEAD", cwd=PRODUCT_ROOT))
    canonical_dirty_entries = git_status_entries(CANONICAL_PRODUCT_ROOT)
    canonical_dirty_paths = dirty_paths_from_entries(canonical_dirty_entries)
    overlap = path_sets_overlap(canonical_dirty_paths, integration_paths)
    if overlap:
        preview = ", ".join(sorted(overlap)[:12])
        raise SystemExit(f"canonical checkout dirty files overlap integration paths: {preview}")

    integration_ref = fetch_product_branch_into_canonical() if product_checkout_uses_standalone_git() else PRODUCT_WORKTREE_BRANCH
    merge_output = git_text("merge", "--ff-only", integration_ref, cwd=CANONICAL_PRODUCT_ROOT)
    after = product_worktree_status(source_branch)
    if after.get("product_ahead") or after.get("source_ahead") or after.get("integration_blocked"):
        raise SystemExit("product worktree integration did not finish cleanly")
    record_product_worktree_sync(
        "product_worktree_integrate",
        after,
        {
            "before_source_head": before_source_head,
            "before_product_head": before_product_head,
            "after_source_head": after.get("canonical_source_head"),
            "after_product_head": after.get("product_head"),
            "canonical_dirty_files_allowed": sorted(canonical_dirty_paths),
            "integration_ref": integration_ref,
            "integration_paths": sorted(integration_paths),
        },
    )
    return {
        "before": status,
        "after": after,
        "before_source_head": before_source_head,
        "before_product_head": before_product_head,
        "after_source_head": after.get("canonical_source_head"),
        "after_product_head": after.get("product_head"),
        "canonical_dirty_files_allowed": sorted(canonical_dirty_paths),
        "integration_ref": integration_ref,
        "integration_paths": sorted(integration_paths),
        "rebase_output": rebase_output,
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


def worker_extra_writable_roots(*, allow_staging_release: bool) -> list[Path]:
    """Return extra Codex writable roots required by a worker lane."""

    if allow_staging_release:
        return list(RELEASE_WORKER_WRITABLE_ROOTS)
    return []


def build_worker_prompt(
    user_prompt: str,
    done_token: str,
    *,
    display_name: str,
    allow_staging_release: bool = False,
    allow_product_commit: bool = False,
    allow_merge_resolution: bool = False,
) -> str:
    """Wrap a worker prompt with control-plane boundaries and completion sentinel."""

    if not done_token.startswith(WORKER_DONE_PREFIX):
        raise SystemExit("worker done token must use the configured prefix")
    done_suffix = done_token.removeprefix(WORKER_DONE_PREFIX)
    if allow_staging_release:
        product_boundary = (
            "- Release worker exception: keep control-plane files under codex-automation/apps/route2048, but the staging "
            "release may use /Users/takatoshi/workspace/apps/route2048 for branch-ref promotion and workspace-deploy evidence. "
            "Do not make arbitrary product edits there."
        )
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
    elif allow_merge_resolution:
        product_boundary = (
            "- Keep product investigation and edits under codex-automation/.worktrees/route2048 unless the merge-resolution "
            "workorder explicitly requires carrying forward existing canonical dirty edits."
        )
        escalation_boundary = (
            "- Stop and ask before touching auth, security, payments, billing, deploy/provider state, DB schema, "
            "migrations, secrets, dependency updates, destructive cleanup, broad refactors, cross-service behavior, "
            "or ambiguous product/UX specifications."
        )
        operation_boundary = (
            "- Merge-resolution worker exception: you may read both apps/route2048 and "
            "codex-automation/.worktrees/route2048, and may edit only the files required by the explicit merge-resolution "
            "workorder. Prefer resolving into codex-automation/.worktrees/route2048 and committing there with explicit pathspecs. "
            "Edit apps/route2048 only when the workorder explicitly requires carrying forward existing canonical dirty edits. "
            "Do not deploy, run Docker, run migrations, destroy resources, change Auth0, change secrets, mutate provider state, push, "
            "or use git add ."
        )
    elif allow_product_commit:
        product_boundary = "- Keep product investigation and edits under codex-automation/.worktrees/route2048."
        escalation_boundary = "- Stop and ask before touching auth, security, payments, billing, deploy, provider state, DB schema, migrations, secrets, dependency updates, destructive cleanup, broad refactors, cross-service behavior, or ambiguous product/UX specifications."
        operation_boundary = (
            "- Fix worker exception: product edits and explicit-path git commit are allowed only inside "
            "codex-automation/.worktrees/route2048 and only for the current workorder. Do not deploy, run Docker, "
            "run migrations, destroy resources, change Auth0, change secrets, mutate provider state, push, or edit apps/route2048 directly."
        )
    else:
        product_boundary = "- Keep product investigation and edits under codex-automation/.worktrees/route2048."
        escalation_boundary = "- Stop and ask before touching auth, security, payments, billing, deploy, provider state, DB schema, migrations, secrets, dependency updates, destructive cleanup, broad refactors, cross-service behavior, or ambiguous product/UX specifications."
        operation_boundary = "- Do not deploy, run Docker, run migrations, destroy resources, change Auth0, change secrets, mutate provider state, stage, commit, or push."
    return "\n".join(
        [
            f"Thread title: {display_name}",
            "",
            "You are a route2048 automation worker controlled by the automation control plane.",
            "",
            "Boundaries:",
            "- Keep control-plane state, queue, workorders, result JSON, and registry under codex-automation/apps/route2048.",
            product_boundary,
            "- Do not edit apps/route2048 unless the workorder is an explicit promotion or merge-resolution task.",
            escalation_boundary,
            operation_boundary,
            "",
            worker_network_preflight_prompt(),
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
    extra_writable_roots: list[Path] | None = None,
    network_access_required: bool = False,
) -> list[str]:
    """Build an interactive Codex CLI command, not `codex exec`."""

    base = [
        "codex",
        "-c",
        "check_for_update_on_startup=false",
        "-c",
        "tui.check_for_update_on_startup=false",
        "-c",
        "updates.check_for_update_on_startup=false",
    ]
    if sandbox == "workspace-write" and network_access_required:
        base.extend(["-c", WORKER_NETWORK_CONFIG_OVERRIDE])
    base.extend(
        [
            "-C",
            codex_cd_arg(),
        ]
    )
    for root in extra_writable_roots or []:
        base.extend(["--add-dir", str(root)])
    base.extend(
        [
            "-s",
            sandbox,
            "-a",
            approval_policy,
            "--no-alt-screen",
        ]
    )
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
set update_skip_sent 0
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

proc maybe_skip_update_prompt {} {
    global transcript update_skip_sent timeout
    if {$update_skip_sent != 0} {
        return
    }
    if {[string first "Update" $transcript] < 0 && [string first "update" $transcript] < 0} {
        return
    }
    if {[string first "Skip until next version" $transcript] >= 0} {
        send -- "3\r"
        set update_skip_sent 1
        set timeout 20
        return
    }
    if {[string first "Skip" $transcript] >= 0 && [string first "Press enter to continue" $transcript] >= 0} {
        send -- "2\r"
        set update_skip_sent 1
        set timeout 20
    }
}

spawn {*}$cmd
expect {
    -re "Update available!" {
        append transcript $expect_out(0,string)
        maybe_skip_update_prompt
        exp_continue
    }
    -re "Update now.*Skip" {
        append transcript $expect_out(0,string)
        maybe_skip_update_prompt
        exp_continue
    }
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
        maybe_skip_update_prompt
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
    env["CI"] = "1"
    env["NO_COLOR"] = "1"
    env["NO_UPDATE_NOTIFIER"] = "1"
    env["CODEX_DISABLE_AUTO_UPDATE"] = "1"
    env["CODEX_DISABLE_UPDATE_CHECK"] = "1"
    env["CODEX_NO_UPDATE_NOTIFIER"] = "1"
    env["GH_PROMPT_DISABLED"] = "1"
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


def worker_run_path(run_id: str) -> Path:
    """Return the detached worker runner input file path."""

    return WORKER_RUNS_ROOT / f"{run_id}.json"


def worker_run_result_path(run_id: str) -> Path:
    """Return the detached worker runner result file path."""

    return WORKER_RUNS_ROOT / f"{run_id}.result.json"


def worker_run_log_path(run_id: str) -> Path:
    """Return the detached worker runner log path."""

    return WORKER_RUNS_ROOT / f"{run_id}.log"


def start_detached_worker_runner(run_payload: dict[str, Any]) -> dict[str, Any]:
    """Start a detached worker runner process and return process metadata."""

    run_id = str(run_payload["run_id"])
    run_path = worker_run_path(run_id)
    result_path = worker_run_result_path(run_id)
    log_path = worker_run_log_path(run_id)
    run_payload = dict(run_payload)
    run_payload["run_path"] = workspace_relative(run_path)
    run_payload["runner_result_path"] = workspace_relative(result_path)
    run_payload["runner_log_path"] = workspace_relative(log_path)
    write_json(run_path, run_payload)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log_file:
        process = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "worker-runner",
                "--run-file",
                str(run_path),
            ],
            cwd=WORKSPACE_ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    return {
        "runner_pid": process.pid,
        "runner_run_id": run_id,
        "runner_run_path": workspace_relative(run_path),
        "runner_result_path": workspace_relative(result_path),
        "runner_log_path": workspace_relative(log_path),
        "runner_status": "running",
    }


def worker_runner(args: argparse.Namespace) -> dict[str, Any]:
    """Run a detached interactive Codex worker from a run payload file."""

    run_path = resolve_control_path(args.run_file)
    payload = read_json(run_path)
    if not isinstance(payload, dict):
        raise SystemExit(f"worker run payload must be a JSON object: {workspace_relative(run_path)}")
    result_path = resolve_control_path(str(payload["runner_result_path"]))
    started_at = now_iso()
    try:
        result = run_interactive_codex(
            payload["argv"],
            prompt=payload["prompt"],
            done_token=payload["done_token"],
            resume_session_id=payload.get("resume_session_id") or None,
            timeout_seconds=int(payload["timeout_seconds"]),
        )
        thread_registration = register_codex_thread_title(result["session_id"], str(payload["display_name"]))
        output = {
            "ok": True,
            "done_token": payload["done_token"],
            "duration_seconds": result["duration_seconds"],
            "exit_code": result["exit_code"],
            "finished_at": now_iso(),
            "conflict_key": payload.get("conflict_key", ""),
            "output_bytes": result["output_bytes"],
            "owner_area": payload.get("owner_area", ""),
            "run_id": payload["run_id"],
            "session_id": result["session_id"],
            "started_at": started_at,
            "thread_registration": thread_registration,
            "worker_lane": payload.get("worker_lane", ""),
            "workorder_id": payload["workorder_id"],
        }
        write_json(result_path, output)
        return output
    except BaseException as exc:
        session_id = str(payload.get("resume_session_id", ""))
        error = str(exc)
        output = {
            "ok": False,
            "error": error,
            "failure_phase": classify_worker_runner_failure(error, session_id),
            "finished_at": now_iso(),
            "conflict_key": payload.get("conflict_key", ""),
            "owner_area": payload.get("owner_area", ""),
            "run_id": payload.get("run_id", ""),
            "session_id": session_id,
            "started_at": started_at,
            "worker_lane": payload.get("worker_lane", ""),
            "workorder_id": payload.get("workorder_id", ""),
        }
        write_json(result_path, output)
        return output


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


def read_approvals() -> dict[str, Any]:
    """Read explicit operator approvals for otherwise gated control-plane work."""

    if not APPROVALS_PATH.exists():
        return {}
    payload = read_json(APPROVALS_PATH)
    if not isinstance(payload, dict):
        raise SystemExit(f"approvals file must be a JSON object: {workspace_relative(APPROVALS_PATH)}")
    return payload


def legacy_readonly_revalidation_approval(finding: dict[str, Any]) -> dict[str, Any] | None:
    """Return the explicit read-only approval entry for a legacy finding, if any."""

    approvals = read_approvals()
    section = approvals.get("legacy_readonly_revalidation")
    if not isinstance(section, dict) or section.get("enabled") is False:
        return None
    finding_paths = {str(path) for path in section.get("finding_paths", []) if path}
    finding_stems = {str(stem) for stem in section.get("finding_stems", []) if stem}
    if finding.get("source_path") in finding_paths or finding.get("stem") in finding_stems:
        return section
    return None


def is_cross_service_owner(owner_areas: list[str]) -> bool:
    """Return whether owner metadata spans multiple service-like areas."""

    service_areas = {area for area in owner_areas if area in SERVICE_OWNER_AREAS}
    return len(service_areas) > 1


def approval_gate_reasons(finding: dict[str, Any]) -> list[str]:
    """Return the explicit reasons a finding must go through human judgment."""

    reasons: list[str] = []
    categories = set(finding["categories"])
    owner_areas = set(finding["owner_areas"])
    if finding["priority"].upper() == "P1":
        reasons.append("P1 priority")
    if finding["severity"] == "high":
        reasons.append("high severity")
    if "security_or_secret" in categories:
        reasons.append("security_or_secret category")
    approval_owners = sorted(owner_areas & APPROVAL_OWNER_TERMS)
    if approval_owners:
        reasons.append(f"approval-gated owner area: {', '.join(approval_owners)}")
    if is_cross_service_owner(finding["owner_areas"]):
        reasons.append("cross-service owner scope")
    if "refactor" in categories:
        reasons.append("refactor category")

    searchable = " ".join(
        [
            finding["title"],
            finding["filename"],
            " ".join(finding["categories"]),
            " ".join(finding["owner_areas"]),
        ]
    ).lower()
    matched_terms = sorted({term for term in APPROVAL_TEXT_TERMS if term in searchable})
    if matched_terms:
        reasons.append(f"approval keyword: {', '.join(matched_terms[:6])}")
    return reasons


def requires_approval(finding: dict[str, Any]) -> bool:
    """Classify findings that must stay approval-gated."""

    return bool(approval_gate_reasons(finding))


def import_bucket_for(finding: dict[str, Any]) -> str:
    """Choose the dry-run import bucket for one legacy finding."""

    if finding["legacy_status"] == "done":
        return "legacy_done_superseded"
    if finding["legacy_status"] != "open":
        return f"legacy_{finding['legacy_status']}"
    if requires_approval(finding):
        if legacy_readonly_revalidation_approval(finding):
            return "worker_revalidate_low" if finding["effort"] == "low" else "worker_revalidate_medium"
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
        approval = legacy_readonly_revalidation_approval(finding)
        proposal = {
            "id": f"legacy-import-{bucket}-{finding['stem']}",
            "approval_gate_reasons": approval_gate_reasons(finding),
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
        if approval:
            proposal.update(
                {
                    "approval_id": approval.get("approval_id", "legacy-readonly-revalidation"),
                    "approved_at": approval.get("approved_at", ""),
                    "approved_by": approval.get("approved_by", ""),
                    "approval_scope": "read_only_revalidation",
                    "readonly_revalidation_only": True,
                }
            )
        proposals.append(proposal)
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


def next_dispatchable_proposal(queue: list[dict[str, Any]], excluded_routing_keys: set[str] | None = None) -> dict[str, Any] | None:
    """Select the next safe legacy finding proposal that is not already queued."""

    excluded_routing_keys = excluded_routing_keys or set()
    proposals = build_legacy_import_proposals(read_legacy_findings())
    dispatchable = [
        proposal
        for proposal in proposals
        if proposal["bucket"] in DISPATCHABLE_BUCKETS
        and proposal["status"] == "pending"
        and not proposal_has_queue_item(queue, proposal)
        and item_routing_key(enrich_item_worker_routing(dict(proposal))) not in excluded_routing_keys
    ]
    dispatchable.sort(key=lambda proposal: (DISPATCHABLE_BUCKETS.index(proposal["bucket"]), proposal["id"]))
    return dispatchable[0] if dispatchable else None


def proposal_has_queue_item(queue: list[dict[str, Any]], proposal: dict[str, Any]) -> bool:
    """Return whether a legacy proposal already has a queue/workorder thread."""

    proposal_id = str(proposal.get("id") or "")
    source_path = str(proposal.get("source_path") or "")
    for item in queue:
        item_id = str(item.get("id") or "")
        if item_id == proposal_id or str(item.get("source_proposal_id") or "") == proposal_id:
            return True
        if (
            source_path
            and item.get("kind") in {"legacy_finding_import", DECISION_WORKORDER_KIND, "legacy_finding_fix"}
            and str(item.get("source_path") or "") == source_path
        ):
            return True
    return False


def next_decision_proposal(queue: list[dict[str, Any]], excluded_routing_keys: set[str] | None = None) -> dict[str, Any] | None:
    """Select the next approval-gated legacy finding that needs a visible decision thread."""

    excluded_routing_keys = excluded_routing_keys or set()
    proposals = build_legacy_import_proposals(read_legacy_findings())
    decision_candidates = [
        proposal
        for proposal in proposals
        if proposal["bucket"] == "approval_needed"
        and proposal["status"] == "blocked"
        and not proposal_has_queue_item(queue, proposal)
        and item_routing_key(enrich_item_worker_routing(dict(proposal))) not in excluded_routing_keys
    ]
    decision_candidates.sort(key=lambda proposal: (proposal["priority"], proposal["severity"], proposal["id"]))
    return decision_candidates[0] if decision_candidates else None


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
    enrich_item_worker_routing(item)
    item["display_name"] = display_name_for_item(item)
    return item


def queue_item_from_decision_proposal(proposal: dict[str, Any]) -> dict[str, Any]:
    """Create a read-only decision workorder from an approval-gated legacy proposal."""

    timestamp = now_iso()
    item = dict(proposal)
    item.update(
        {
            "attempts": 0,
            "created_at": timestamp,
            "decision_required": True,
            "dispatch_owner_area": normalized_owner_area(proposal["owner_area"]),
            "id": proposal["id"],
            "kind": DECISION_WORKORDER_KIND,
            "source_proposal_id": proposal["id"],
            "status": "pending",
            "summary": f"Explain approval-gated legacy finding `{proposal['title']}` in a Codex App worker thread.",
            "updated_at": timestamp,
        }
    )
    enrich_item_worker_routing(item)
    item["display_name"] = display_name_for_item(item)
    return item


def local_date_key() -> str:
    """Return the local date key used for daily discovery queue ids."""

    return dt.datetime.now().astimezone().strftime("%Y%m%d")


def discovery_item_id(area: dict[str, Any], date_key: str | None = None) -> str:
    """Return the deterministic daily discovery queue id for a worker lane."""

    date_part = date_key or local_date_key()
    lane_id = str(area.get("worker_lane") or default_worker_lane(str(area["owner_area"])))
    return f"discovery-{date_part}-{lane_id}"


def discovery_area_daily_items(
    queue: list[dict[str, Any]], owner_area: str, worker_lane: str, date_key: str
) -> list[dict[str, Any]]:
    """Return today's discovery items for one lane."""

    base_id = f"discovery-{date_key}-{worker_lane}"
    date_prefix = f"{date_key[:4]}-{date_key[4:6]}-{date_key[6:8]}"
    items: list[dict[str, Any]] = []
    for item in queue:
        if item.get("kind") != "discovery_scan":
            continue
        routed_item = enrich_item_worker_routing(dict(item))
        item_id = str(routed_item.get("id") or "")
        created_at = str(routed_item.get("created_at") or "")
        id_matches = item_id == base_id or item_id.startswith(f"{base_id}-r")
        created_matches = (
            routed_item.get("dispatch_owner_area") == owner_area
            and routed_item.get("dispatch_worker_lane") == worker_lane
            and created_at.startswith(date_prefix)
        )
        if id_matches or created_matches:
            items.append(routed_item)
    return items


def discovery_item_id_for_queue(area: dict[str, Any], queue: list[dict[str, Any]], date_key: str | None = None) -> str:
    """Return the next stable same-day discovery id for a lane."""

    date_part = date_key or local_date_key()
    owner_area = str(area["owner_area"])
    worker_lane = str(area.get("worker_lane") or default_worker_lane(owner_area))
    base_id = discovery_item_id(area, date_part)
    existing_ids = {
        str(item.get("id") or "")
        for item in discovery_area_daily_items(queue, owner_area, worker_lane, date_part)
    }
    if base_id not in existing_ids:
        return base_id
    round_number = 2
    while f"{base_id}-r{round_number}" in existing_ids:
        round_number += 1
    return f"{base_id}-r{round_number}"


def discovery_area_has_recent_queue_item(queue: list[dict[str, Any]], owner_area: str, worker_lane: str, date_key: str) -> bool:
    """Return whether today's queue has an active discovery for the lane."""

    for routed_item in discovery_area_daily_items(queue, owner_area, worker_lane, date_key):
        if routed_item.get("status") in ACTIVE_DISCOVERY_STATUSES:
            return True
    return False


def known_problem_titles_for_lane(queue: list[dict[str, Any]], worker_lane: str, limit: int = 8) -> list[str]:
    """Return short known-problem titles for a discovery worker to avoid duplicates."""

    titles: list[str] = []
    for item in queue:
        routed_item = enrich_item_worker_routing(dict(item))
        if routed_item.get("dispatch_worker_lane") != worker_lane:
            continue
        title = str(routed_item.get("title") or routed_item.get("display_name") or routed_item.get("id") or "").strip()
        if title and title not in titles:
            titles.append(title)
        if len(titles) >= limit:
            break
    return titles


def queue_item_from_discovery_area(area: dict[str, Any], queue: list[dict[str, Any]]) -> dict[str, Any]:
    """Create a read-only discovery scan queue item."""

    timestamp = now_iso()
    owner_area = str(area["owner_area"])
    worker_lane = str(area.get("worker_lane") or default_worker_lane(owner_area))
    item_id = discovery_item_id_for_queue(area, queue)
    title = str(area["title"])
    item = {
        "attempts": 0,
        "bucket": "new_discovery",
        "created_at": timestamp,
        "dispatch_owner_area": owner_area,
        "dispatch_worker_lane": worker_lane,
        "focus": list(area.get("focus") or []),
        "id": item_id,
        "kind": "discovery_scan",
        "known_problem_titles": known_problem_titles_for_lane(queue, worker_lane),
        "owner_area": owner_area,
        "paths": list(area.get("paths") or []),
        "priority": "P3",
        "risk": "read_only",
        "severity": "unknown",
        "status": "pending",
        "summary": f"Read-only discovery scan for new route2048 issues in `{owner_area}`.",
        "title": title,
        "updated_at": timestamp,
    }
    enrich_item_worker_routing(item)
    item["display_name"] = display_name_for_item(item)
    return item


def next_discovery_candidate(queue: list[dict[str, Any]], excluded_routing_keys: set[str] | None = None) -> dict[str, Any] | None:
    """Return the next owner-area discovery scan that can run today."""

    excluded_routing_keys = excluded_routing_keys or set()
    candidates = discovery_queue_candidates(queue, excluded_routing_keys)
    return candidates[0] if candidates else None


def discovery_queue_candidates(queue: list[dict[str, Any]], excluded_routing_keys: set[str] | None = None) -> list[dict[str, Any]]:
    """Return every owner-area discovery scan that can run today."""

    excluded_routing_keys = excluded_routing_keys or set()
    date_key = local_date_key()
    candidates: list[dict[str, Any]] = []
    for area in DISCOVERY_AREAS:
        owner_area = str(area["owner_area"])
        worker_lane = str(area.get("worker_lane") or default_worker_lane(owner_area))
        lane = validate_worker_lane(owner_area, worker_lane)
        routing_key = str(lane.get("conflict_key") or worker_lane)
        if routing_key in excluded_routing_keys:
            continue
        if discovery_area_has_recent_queue_item(queue, owner_area, worker_lane, date_key):
            continue
        candidates.append(queue_item_from_discovery_area(area, queue))
    return candidates


def path_has_prefix(path: str, prefixes: list[str]) -> bool:
    """Return whether a path is inside any prefix."""

    normalized = path.strip("/")
    for prefix in prefixes:
        normalized_prefix = str(prefix).strip("/")
        if not normalized_prefix or normalized_prefix == ".":
            return True
        if normalized == normalized_prefix or normalized.startswith(f"{normalized_prefix}/"):
            return True
    return False


def safe_git_changed_paths(left_ref: str, right_ref: str, *, cwd: Path) -> list[str]:
    """Return changed paths for discovery signals without turning ref drift into a hard failure."""

    try:
        return git_changed_paths(left_ref, right_ref, cwd=cwd)
    except (subprocess.CalledProcessError, OSError, SystemExit):
        return []


def safe_dirty_paths(cwd: Path) -> list[str]:
    """Return dirty paths for discovery signals without blocking dispatch."""

    try:
        return sorted(dirty_paths_from_entries(git_status_entries(cwd)))
    except (subprocess.CalledProcessError, OSError, SystemExit):
        return []


def discovery_lane_history(queue: list[dict[str, Any]], worker_lane: str) -> dict[str, Any]:
    """Return compact queue history for one discovery lane."""

    items = [
        enrich_item_worker_routing(dict(item))
        for item in queue
        if item.get("kind") == "discovery_scan"
        and enrich_item_worker_routing(dict(item)).get("dispatch_worker_lane") == worker_lane
    ]
    last_created = max((str(item.get("created_at") or "") for item in items), default="")
    return {
        "active_count": sum(1 for item in items if item.get("status") in {"pending", "dispatched", "result_requested"}),
        "completed_count": sum(1 for item in items if item.get("status") not in {"pending", "dispatched", "result_requested"}),
        "finding_count": sum(1 for item in items if item.get("result_status") == "discovery_findings"),
        "last_created_at": last_created,
        "needs_user_count": sum(1 for item in items if item.get("status") == "needs_user"),
    }


def discovery_signal_context(queue: list[dict[str, Any]]) -> dict[str, Any]:
    """Build lightweight signals that help the LLM choose discovery lanes."""

    changed_since_staging = safe_git_changed_paths("staging", "develop", cwd=CANONICAL_PRODUCT_ROOT)
    changed_in_worktree = safe_git_changed_paths("develop", "HEAD", cwd=PRODUCT_ROOT) if PRODUCT_ROOT.exists() else []
    return {
        "canonical_dirty_paths": safe_dirty_paths(CANONICAL_PRODUCT_ROOT) if CANONICAL_PRODUCT_ROOT.exists() else [],
        "changed_since_staging": changed_since_staging,
        "product_worktree_dirty_paths": safe_dirty_paths(PRODUCT_ROOT) if PRODUCT_ROOT.exists() else [],
        "product_worktree_changed_paths": changed_in_worktree,
        "queue_counts": {
            "approval_needed": sum(1 for item in queue if item.get("status") == "needs_user"),
            "discovery_scan": sum(1 for item in queue if item.get("kind") == "discovery_scan"),
            "pending": sum(1 for item in queue if item.get("status") == "pending"),
            "result_requested": sum(1 for item in queue if item.get("status") == "result_requested"),
        },
    }


def discovery_candidate_card(item: dict[str, Any], queue: list[dict[str, Any]], signal_context: dict[str, Any]) -> dict[str, Any]:
    """Return a planner card for one discovery candidate."""

    paths = [str(path) for path in item.get("paths") or []]
    changed_paths = [
        path
        for path in list(signal_context.get("changed_since_staging") or [])
        + list(signal_context.get("product_worktree_changed_paths") or [])
        + list(signal_context.get("canonical_dirty_paths") or [])
        + list(signal_context.get("product_worktree_dirty_paths") or [])
        if path_has_prefix(str(path), paths)
    ]
    history = discovery_lane_history(queue, str(item.get("dispatch_worker_lane") or item.get("worker_lane") or ""))
    score = 0
    score += min(8, len(changed_paths)) * 3
    score += min(5, int(history.get("finding_count", 0))) * 2
    score += min(4, int(history.get("needs_user_count", 0))) * 2
    if not history.get("last_created_at"):
        score += 4
    elif (timestamp_age_hours(history.get("last_created_at")) or 0) > 48:
        score += 3
    elif (timestamp_age_hours(history.get("last_created_at")) or 0) > 24:
        score += 1
    return {
        "id": item["id"],
        "conflict_key": item.get("conflict_key", ""),
        "focus": list(item.get("focus") or [])[:5],
        "history": history,
        "known_problem_titles": list(item.get("known_problem_titles") or [])[:8],
        "owner_area": item.get("dispatch_owner_area") or item.get("owner_area"),
        "paths": paths[:8],
        "score": score,
        "signals": {
            "changed_path_count": len(changed_paths),
            "changed_path_examples": changed_paths[:8],
        },
        "title": item.get("title", ""),
        "worker_lane": item.get("dispatch_worker_lane") or item.get("worker_lane"),
    }


def deterministic_discovery_plan(cards: list[dict[str, Any]], *, max_dispatches: int) -> list[str]:
    """Return a stable non-LLM discovery ordering from local signals."""

    ordered = sorted(
        cards,
        key=lambda card: (
            -int(card.get("score") or 0),
            int(card.get("candidate_order") or 0),
        ),
    )
    return [str(card["id"]) for card in ordered[:max_dispatches]]


def run_discovery_planner_llm(cards: list[dict[str, Any]], *, max_dispatches: int, signal_context: dict[str, Any]) -> dict[str, Any]:
    """Ask Codex to choose an opportunistic batch of discovery lanes."""

    codex_path = shutil.which("codex")
    if not codex_path:
        return {"ok": False, "selected_ids": [], "reason_ja": "codex CLI が見つからないため fallback を使います。", "confidence": 0}
    prompt_payload = {
        "candidate_discovery_lanes": cards[:DISCOVERY_PLANNER_MAX_CANDIDATES],
        "max_dispatches": max_dispatches,
        "selection_policy": [
            "Choose 0 to max_dispatches candidates that are worth running now.",
            "Prefer areas that look underexplored, recently changed, historically finding-rich, or high impact.",
            "Select multiple independent lanes when useful; do not select near-duplicates.",
            "Do not select ids outside candidate_discovery_lanes.",
            "The caller will enforce lane conflicts and worker caps; your job is prioritization.",
        ],
        "signal_context": {
            "queue_counts": signal_context.get("queue_counts", {}),
            "changed_since_staging_count": len(signal_context.get("changed_since_staging") or []),
            "canonical_dirty_count": len(signal_context.get("canonical_dirty_paths") or []),
            "product_worktree_changed_count": len(signal_context.get("product_worktree_changed_paths") or []),
            "product_worktree_dirty_count": len(signal_context.get("product_worktree_dirty_paths") or []),
        },
    }
    prompt = (
        "You are the route2048 automation discovery planner.\n"
        "Pick the discovery lanes that an expert autonomous maintainer should start in this heartbeat.\n"
        "Return only JSON matching the provided schema. Write `reason_ja` as concise natural Japanese.\n\n"
        f"{json.dumps(prompt_payload, ensure_ascii=False, indent=2)}\n"
    )
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".schema.json", delete=False) as schema_file:
        json.dump(DISCOVERY_PLANNER_SCHEMA, schema_file, ensure_ascii=False)
        schema_path = schema_file.name
    output_path = ""
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as output_file:
            output_path = output_file.name
        completed = subprocess.run(
            [
                codex_path,
                "exec",
                "-C",
                str(AUTOMATION_ROOT),
                "-s",
                "read-only",
                "--ephemeral",
                "--color",
                "never",
                "--output-schema",
                schema_path,
                "--output-last-message",
                output_path,
                "-",
            ],
            cwd=WORKSPACE_ROOT,
            input=prompt,
            text=True,
            capture_output=True,
            timeout=DISCOVERY_PLANNER_TIMEOUT_SECONDS,
            check=False,
        )
        output_text = Path(output_path).read_text(encoding="utf-8", errors="replace") if output_path else ""
        parsed = parse_json_object(output_text) or parse_json_object(completed.stdout) or parse_json_object(completed.stderr)
        if completed.returncode != 0 or not parsed:
            tail = (completed.stdout + completed.stderr)[-800:]
            return {"ok": False, "selected_ids": [], "reason_ja": f"discovery planner が JSON を返せませんでした: {tail}", "confidence": 0}
        parsed["ok"] = True
        return parsed
    except subprocess.TimeoutExpired:
        return {"ok": False, "selected_ids": [], "reason_ja": "discovery planner がタイムアウトしたため fallback を使います。", "confidence": 0}
    finally:
        Path(schema_path).unlink(missing_ok=True)
        if output_path:
            Path(output_path).unlink(missing_ok=True)


def plan_discovery_batch(
    queue: list[dict[str, Any]],
    read_excluded_routing_keys: set[str],
    *,
    max_dispatches: int,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Return a validated, AI-prioritized batch of new discovery items."""

    if max_dispatches <= 0:
        return {"items": [], "planner": {"ok": True, "selected_ids": [], "reason_ja": "新規探索 dispatch 上限が 0 です。", "confidence": 1}}
    candidates = discovery_queue_candidates(queue, read_excluded_routing_keys)
    if not candidates:
        return {"items": [], "planner": {"ok": True, "selected_ids": [], "reason_ja": "今日起動できる新規探索候補がありません。", "confidence": 1}}
    signal_context = discovery_signal_context(queue)
    cards = [
        discovery_candidate_card(item, queue, signal_context)
        for item in candidates[:DISCOVERY_PLANNER_MAX_CANDIDATES]
    ]
    for index, card in enumerate(cards):
        card["candidate_order"] = index
    fallback_ids = deterministic_discovery_plan(cards, max_dispatches=max_dispatches)
    planner = (
        run_discovery_planner_llm(cards, max_dispatches=max_dispatches, signal_context=signal_context)
        if use_llm and len(cards) > 1
        else {"ok": True, "selected_ids": fallback_ids, "reason_ja": "候補が少ないため deterministic fallback で選びました。", "confidence": 1}
    )
    selected_ids = [str(value) for value in planner.get("selected_ids") or []]
    if not selected_ids:
        selected_ids = fallback_ids
    candidates_by_id = {str(item["id"]): item for item in candidates}
    card_by_id = {str(card["id"]): card for card in cards}
    selected_items: list[dict[str, Any]] = []
    selected_routing_keys: set[str] = set()
    for selected_id in selected_ids:
        item = candidates_by_id.get(selected_id)
        if not item:
            continue
        routing_key = item_routing_key(item)
        if routing_key in selected_routing_keys or routing_key in read_excluded_routing_keys:
            continue
        selected_routing_keys.add(routing_key)
        item = dict(item)
        card = card_by_id.get(selected_id, {})
        item["discovery_planner"] = {
            "confidence": planner.get("confidence", 0),
            "reason_ja": str(planner.get("reason_ja") or "")[:1200],
            "score": card.get("score", 0),
            "source": "llm" if planner.get("ok") and use_llm and len(cards) > 1 else "deterministic",
            "version": DISCOVERY_PLANNER_VERSION,
        }
        selected_items.append(item)
        if len(selected_items) >= max_dispatches:
            break
    return {
        "candidate_count": len(candidates),
        "cards": cards,
        "fallback_ids": fallback_ids,
        "items": selected_items,
        "planner": planner,
    }


def next_planned_discovery_candidate(planned_items: list[dict[str, Any]], excluded_routing_keys: set[str]) -> dict[str, Any] | None:
    """Return the next planned discovery item that is still lane-safe."""

    for item in planned_items:
        if item_routing_key(item) not in excluded_routing_keys:
            return item
    return None


def existing_fix_source_ids(queue: list[dict[str, Any]]) -> set[str]:
    """Return source queue ids already covered by queued fix workorders."""

    source_ids: set[str] = set()
    for item in queue:
        if item.get("kind") != "legacy_finding_fix":
            continue
        if item.get("source_queue_id"):
            source_ids.add(str(item["source_queue_id"]))
        if isinstance(item.get("source_queue_ids"), list):
            source_ids.update(str(source_id) for source_id in item["source_queue_ids"] if source_id)
    return source_ids


def worker_result_command_fingerprint(candidate: dict[str, Any]) -> str:
    """Return a grouping fingerprint for reviewed fix verification commands."""

    verification = candidate.get("verification") if isinstance(candidate.get("verification"), dict) else {}
    commands: list[str] = []
    for key in ("suggested_commands", "already_run"):
        values = verification.get(key) if isinstance(verification, dict) else None
        if not isinstance(values, list):
            continue
        for value in values:
            if isinstance(value, dict) and value.get("command"):
                commands.append(str(value["command"]))
            elif isinstance(value, str):
                commands.append(value)
    if not commands:
        return f"single:{candidate.get('id', '')}"
    return compact_digest(json.dumps(sorted(dict.fromkeys(commands)), ensure_ascii=False))


def fix_group_key(candidate: dict[str, Any]) -> tuple[str, str, str, str]:
    """Return the conservative grouping key for lightweight fix batching."""

    routed = enrich_item_worker_routing(dict(candidate))
    return (
        item_routing_key(routed),
        str(routed.get("risk") or "unknown"),
        str(routed.get("effort") or "unknown"),
        worker_result_command_fingerprint(routed),
    )


def reviewed_fix_candidates(queue: list[dict[str, Any]], excluded_routing_keys: set[str] | None = None) -> list[dict[str, Any]]:
    """Return reviewed findings that are ready for autonomous fix workers."""

    excluded_routing_keys = excluded_routing_keys or set()
    existing_fix_sources = existing_fix_source_ids(queue)
    candidates = [
        enrich_item_worker_routing(dict(item))
        for item in queue
        if item.get("kind") in {"legacy_finding_import", "discovery_scan"}
        and item.get("status") == "reviewed"
        and item.get("next_action") == "fix_with_worker"
        and str(item.get("id")) not in existing_fix_sources
        and not item.get("needs_user")
        and item_routing_key(enrich_item_worker_routing(dict(item))) not in excluded_routing_keys
    ]
    candidates.sort(
        key=lambda item: (
            RISK_SORT_ORDER.get(str(item.get("risk") or "unknown"), RISK_SORT_ORDER["unknown"]),
            EFFORT_SORT_ORDER.get(str(item.get("effort") or "unknown"), EFFORT_SORT_ORDER["unknown"]),
            str(item.get("id") or ""),
        )
    )
    return candidates


def next_fix_candidate_group(queue: list[dict[str, Any]], excluded_routing_keys: set[str] | None = None) -> list[dict[str, Any]]:
    """Return the next same-lane reviewed finding group for a fix worker."""

    candidates = reviewed_fix_candidates(queue, excluded_routing_keys)
    if not candidates:
        return []
    first = candidates[0]
    group_key = fix_group_key(first)
    return [candidate for candidate in candidates if fix_group_key(candidate) == group_key][:MAX_FINDINGS_PER_FIX_WORKORDER]


def queue_item_from_fix_candidates(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Create a fix-worker queue item from reviewed finding candidates."""

    if not candidates:
        raise SystemExit("fix candidate group must not be empty")
    timestamp = now_iso()
    candidates = [enrich_item_worker_routing(dict(candidate)) for candidate in candidates]
    first = candidates[0]
    source_queue_ids = [str(candidate["id"]) for candidate in candidates]
    source_paths = [str(candidate.get("source_path") or "") for candidate in candidates if candidate.get("source_path")]
    item_id = f"fix-{source_queue_ids[0]}" if len(candidates) == 1 else f"fix-batch-{compact_digest('|'.join(source_queue_ids))}"
    title = (
        f"Fix {first.get('title') or source_queue_ids[0]}"
        if len(candidates) == 1
        else f"Fix {len(candidates)} {first.get('lane_label') or first['dispatch_worker_lane']} findings"
    )
    findings = [
        {
            "id": candidate["id"],
            "source_path": candidate.get("source_path", ""),
            "summary": candidate.get("result_summary") or candidate.get("summary", ""),
            "title": candidate.get("title") or candidate["id"],
            "verification": candidate.get("verification", {}),
        }
        for candidate in candidates
    ]
    item = {
        "attempts": 0,
        "created_at": timestamp,
        "dispatch_owner_area": first["dispatch_owner_area"],
        "dispatch_worker_lane": first["dispatch_worker_lane"],
        "conflict_key": first["conflict_key"],
        "effort": first.get("effort", ""),
        "findings": findings,
        "id": item_id,
        "kind": "legacy_finding_fix",
        "legacy_status": first.get("legacy_status", ""),
        "owner_area": first.get("owner_area", ""),
        "priority": first.get("priority", ""),
        "risk": first.get("risk", ""),
        "severity": first.get("severity", ""),
        "source_path": source_paths[0] if source_paths else "",
        "source_paths": source_paths,
        "source_queue_id": source_queue_ids[0],
        "source_queue_ids": source_queue_ids,
        "source_result_summaries": [candidate.get("result_summary", "") for candidate in candidates],
        "source_result_summary": first.get("result_summary", ""),
        "status": "pending",
        "summary": (
            f"Autonomously fix reviewed finding `{first.get('title') or source_queue_ids[0]}`."
            if len(candidates) == 1
            else f"Autonomously fix {len(candidates)} reviewed findings in `{first['dispatch_worker_lane']}`."
        ),
        "title": title,
        "updated_at": timestamp,
        "verification": first.get("verification", {}),
    }
    enrich_item_worker_routing(item)
    item["display_name"] = display_name_for_item(item)
    return item


def pending_queue_item(
    queue: list[dict[str, Any]],
    excluded_routing_keys: set[str] | None = None,
    *,
    kinds: set[str] | None = None,
) -> dict[str, Any] | None:
    """Return the oldest pending legacy finding queue item."""

    excluded_routing_keys = excluded_routing_keys or set()
    allowed_kinds = kinds or {"legacy_finding_import", "legacy_finding_fix", APPROVAL_PACKAGE_WORKORDER_KIND, DECISION_WORKORDER_KIND, "discovery_scan"}
    for item in queue:
        if item.get("kind") in allowed_kinds and item.get("status") == "pending":
            if approval_package_pending_is_shadowed(queue, item):
                continue
            if item_routing_key(enrich_item_worker_routing(dict(item))) in excluded_routing_keys:
                continue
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
        if item.get("worker_run_status") == "running":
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
        "warnings": [],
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
    source_head = git_rev(source_branch, cwd=CANONICAL_PRODUCT_ROOT)
    target_head = git_rev(target_branch, cwd=CANONICAL_PRODUCT_ROOT)
    source_ahead, target_ahead = git_left_right(source_branch, target_branch, cwd=CANONICAL_PRODUCT_ROOT)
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
    if current_branch == target_branch:
        status["blocked"] = True
        status["blockers"].append(f"canonical checkout must not be on release target branch {target_branch}")
    elif current_branch != source_branch:
        status["warnings"].append(f"canonical checkout is on {current_branch or '(detached)'}; release uses refs/heads/{target_branch}, not working tree")
    if dirty_files:
        status["warnings"].append("canonical checkout has uncommitted changes; isolated release excludes them")
    if target_ahead:
        status["blocked"] = True
        status["blockers"].append(f"{target_branch} has {target_ahead} commit(s) not in {source_branch}")
    status["candidate"] = bool(source_ahead > 0)
    if source_ahead > 0:
        migration_paths = release_migration_paths(source_branch, target_branch)
        status["migration_paths"] = migration_paths
        if migration_paths:
            status["blocked"] = True
            preview = ", ".join(migration_paths[:5])
            extra = f" and {len(migration_paths) - 5} more" if len(migration_paths) > 5 else ""
            status["blockers"].append(
                "release includes DB migration path(s); staging release worker must not run migrations or destructive DB reset "
                f"without an explicit control-thread approval: {preview}{extra}"
            )
    status["deployable"] = bool(status["candidate"] and not status["blocked"])
    return status


def release_id_for_status(status: dict[str, Any]) -> str:
    """Return a stable release workorder id for a release status."""

    env = str(status["env"])
    source_head = str(status.get("source_head") or "unknown")
    return f"release-{env}-{source_head[:12]}"


def release_migration_paths(source_branch: str, target_branch: str) -> list[str]:
    """Return DB migration paths included in a release ref diff."""

    paths = git_changed_paths(target_branch, source_branch, cwd=CANONICAL_PRODUCT_ROOT)
    migration_paths: list[str] = []
    for path in paths:
        normalized = path.lower()
        if "/migrations/" in normalized or "/alembic/versions/" in normalized:
            migration_paths.append(path)
    return migration_paths


def supersede_stale_release_items(queue: list[dict[str, Any]], *, env: str = "staging") -> bool:
    """Close older release queue items once develop has moved to a newer release head."""

    try:
        status = release_status(env)
    except BaseException:
        return False
    current_source_head = str(status.get("source_head") or "")
    if not current_source_head:
        return False
    current_release_id = release_id_for_status(status)
    changed = False
    for item in queue:
        if item.get("kind") != "staging_release":
            continue
        if item.get("id") == current_release_id:
            continue
        if item.get("status") in CLOSED_QUEUE_STATUSES:
            continue
        item_source_head = str(item.get("source_head") or "")
        if not item_source_head or item_source_head == current_source_head:
            continue
        item["status"] = "superseded"
        item["needs_user"] = False
        item["next_action"] = "no_action"
        item["recommendation"] = "no_action"
        item["superseded_at"] = now_iso()
        item["superseded_by"] = current_release_id
        item["superseded_by_source_head"] = current_source_head
        item["updated_at"] = now_iso()
        changed = True
    return changed


def queue_item_from_release_status(status: dict[str, Any]) -> dict[str, Any]:
    """Create a release queue item from release status."""

    timestamp = now_iso()
    env = str(status["env"])
    source_branch = str(status["source_branch"])
    target_branch = str(status["target_branch"])
    source_head = str(status["source_head"])
    item_id = release_id_for_status(status)
    title = f"Deploy {env} from {source_branch} {source_head[:12]}"
    item = {
        "attempts": 0,
        "created_at": timestamp,
        "current_branch": status.get("current_branch", ""),
        "dirty_files": status.get("dirty_files", []),
        "dispatch_owner_area": RELEASE_OWNER_AREA,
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
        "warnings": status.get("warnings", []),
    }
    enrich_item_worker_routing(item)
    item["display_name"] = display_name_for_item(item)
    return item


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
        "worker_lane": item.get("dispatch_worker_lane", default_worker_lane(RELEASE_OWNER_AREA)),
        "conflict_key": item.get("conflict_key", WORKER_LANES_BY_ID[default_worker_lane(RELEASE_OWNER_AREA)]["conflict_key"]),
        "allowed_paths": item.get("allowed_paths", WORKER_LANES_BY_ID[default_worker_lane(RELEASE_OWNER_AREA)]["paths"]),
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
            "release_worker_writable_roots": [str(path) for path in RELEASE_WORKER_WRITABLE_ROOTS],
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
            "user_message_ja": USER_MESSAGE_JA_SCHEMA,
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
    if item.get("kind") == MERGE_RESOLUTION_KIND:
        result_path = result_path_for_workorder_id(item["id"])
        return {
            "created_at": now_iso(),
            "id": item["id"],
            "kind": MERGE_RESOLUTION_KIND,
            "display_name": item.get("display_name") or display_name_for_item(item),
            "owner_area": "git",
            "worker_lane": item.get("dispatch_worker_lane", "git-merge-resolution"),
            "conflict_key": item.get("conflict_key", "git/merge-resolution"),
            "allowed_paths": item.get("allowed_paths", []),
            "queue_item": item,
            "merge_context": {
                "canonical_product_root": workspace_relative(CANONICAL_PRODUCT_ROOT),
                "product_worktree_root": workspace_relative(PRODUCT_ROOT),
                "product_worktree_branch": PRODUCT_WORKTREE_BRANCH,
                "source_branch": item.get("source_branch", "develop"),
                "source_head": item.get("source_head", ""),
                "product_head": item.get("product_head", ""),
                "product_ahead": item.get("product_ahead", 0),
                "source_ahead": item.get("source_ahead", 0),
                "integration_paths": item.get("integration_paths", []),
                "canonical_dirty_files": item.get("canonical_dirty_files", []),
                "canonical_dirty_overlap": item.get("canonical_dirty_overlap", []),
                "product_dirty_files": item.get("product_dirty_files", []),
                "integration_dirty_overlap": item.get("integration_dirty_overlap", []),
                "blockers": item.get("blockers", []),
            },
            "result_path": workspace_relative(result_path),
            "result_schema": {
                "changed_files": "array of workspace-relative product paths changed while resolving the merge",
                "commit_sha": "commit created on codex/automation-route2048 or develop; empty when blocked",
                "needs_user": "boolean",
                "next_action": "merge_to_develop | ask_user | no_action",
                "recommendation": "merge_to_develop | ask_user | approval_required | no_action",
                "risk": "low | medium | high | unknown",
                "session_id": "Codex worker session id if known; empty string allowed",
                "status": "merge_resolved | merge_blocked | approval_required | failed",
                "summary": "short Japanese or English summary",
                "user_message_ja": USER_MESSAGE_JA_SCHEMA,
                "verification": {
                    "already_run": "array of strings or compact JSON command evidence objects",
                    "suggested_commands": "array of strings or compact JSON command objects",
                },
                "workorder_id": item["id"],
            },
            "safety": {
                "allow_control_plane_result_write": True,
                "allow_canonical_edits": True,
                "allow_product_worktree_edits": True,
                "allow_explicit_path_commit": True,
                "canonical_product_root": workspace_relative(CANONICAL_PRODUCT_ROOT),
                "product_worktree_root": workspace_relative(PRODUCT_ROOT),
                "commit_branch": PRODUCT_WORKTREE_BRANCH,
                "result_write_path": workspace_relative(result_path),
                "forbidden": [
                    "auth/security/payments/billing/deploy/provider/DB/secret/dependency/destructive/broad-refactor/spec changes without explicit human approval",
                    "Docker, migrations, deploy, provider state, push",
                    "git add . or broad staging",
                ],
            },
        }
    if item.get("kind") == "discovery_scan":
        result_path = result_path_for_workorder_id(item["id"])
        return {
            "created_at": now_iso(),
            "id": item["id"],
            "kind": "discovery_scan",
            "display_name": item.get("display_name") or display_name_for_item(item),
            "owner_area": item["dispatch_owner_area"],
            "worker_lane": item.get("dispatch_worker_lane", ""),
            "conflict_key": item.get("conflict_key", ""),
            "allowed_paths": item.get("allowed_paths", []),
            "queue_item": item,
            "result_path": workspace_relative(result_path),
            "result_schema": {
                "changed_files": "empty array for read-only discovery",
                "needs_user": "boolean",
                "next_action": "ask_user | close_candidate | requeue_investigation | no_action",
                "recommendation": "ask_user | more_investigation | no_action",
                "risk": "low | medium | high | unknown",
                "session_id": "Codex worker session id if known; empty string allowed",
                "status": "discovery_findings | discovery_no_findings | approval_required | needs_more_investigation | failed",
                "summary": "short Japanese or English summary of new issues or no-new-issue evidence",
                "user_message_ja": USER_MESSAGE_JA_SCHEMA,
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
                    "product/source edits",
                    "auth/security/payments/billing/deploy/provider/DB/secret/dependency/destructive changes",
                    "Docker, migrations, deploy, provider state, stage, commit, push",
                ],
            },
        }
    if item.get("kind") == APPROVAL_PACKAGE_WORKORDER_KIND:
        result_path = result_path_for_workorder_id(item["id"])
        return {
            "created_at": now_iso(),
            "id": item["id"],
            "kind": APPROVAL_PACKAGE_WORKORDER_KIND,
            "display_name": item.get("display_name") or display_name_for_item(item),
            "owner_area": item["dispatch_owner_area"],
            "worker_lane": item.get("dispatch_worker_lane", ""),
            "conflict_key": item.get("conflict_key", ""),
            "allowed_paths": item.get("allowed_paths", []),
            "approval": item.get("approval", {}),
            "approval_package": {
                "id": item.get("approval_package_id", ""),
                "items": item.get("approval_package_items", []),
                "key": item.get("approval_package_key", ""),
                "recommendation": item.get("approval_package_recommendation", ""),
                "source_dirty_groups": item.get("source_dirty_groups", []),
                "source_dirty_paths": item.get("source_dirty_paths", []),
                "title": item.get("approval_package_title", ""),
            },
            "queue_item": item,
            "result_path": workspace_relative(result_path),
            "result_schema": {
                "changed_files": "array of workspace-relative product paths changed by the approved package",
                "commit_sha": "commit created on codex/automation-route2048; empty only when blocked/failed",
                "fixed_source_queue_ids": "optional array of source queue ids fixed by this workorder",
                "blocked_source_queue_ids": "optional array of source queue ids intentionally left blocked",
                "needs_user": "boolean",
                "next_action": "merge_to_develop | ask_user | requeue_investigation | no_action",
                "recommendation": "fixed | ask_user | approval_required | more_investigation | no_action",
                "risk": "low | medium | high | unknown",
                "session_id": "Codex worker session id if known; empty string allowed",
                "status": "fix_committed | fix_blocked | approval_required | needs_more_investigation | failed",
                "summary": "short Japanese or English summary",
                "user_message_ja": USER_MESSAGE_JA_SCHEMA,
                "verification": {
                    "already_run": "array of strings or compact JSON command evidence objects",
                    "suggested_commands": "array of strings or compact JSON command objects",
                },
                "workorder_id": item["id"],
            },
            "safety": {
                "allow_control_plane_result_write": True,
                "allow_product_edits": True,
                "allow_product_commit": True,
                "allowed_root": "codex-automation/.worktrees/route2048",
                "commit_branch": PRODUCT_WORKTREE_BRANCH,
                "operator_approval_scope": "only the package named in approval_package; stop if the implementation expands beyond that package",
                "result_write_path": workspace_relative(result_path),
                "forbidden": [
                    "production deploy, Docker service startup, running migrations, provider state mutation, Auth0 changes, secret changes, push",
                    "auth/security/payments/billing/deploy/provider/DB/schema/migration/dependency/destructive/broad-refactor changes outside the explicitly approved package",
                    "editing apps/route2048 directly",
                    "git add . or broad staging",
                ],
            },
        }
    if item.get("kind") == "legacy_finding_fix":
        result_path = result_path_for_workorder_id(item["id"])
        return {
            "created_at": now_iso(),
            "id": item["id"],
            "kind": "legacy_finding_fix",
            "display_name": item.get("display_name") or display_name_for_item(item),
            "owner_area": item["dispatch_owner_area"],
            "worker_lane": item.get("dispatch_worker_lane", ""),
            "conflict_key": item.get("conflict_key", ""),
            "allowed_paths": item.get("allowed_paths", []),
            "findings": item.get("findings", []),
            "queue_item": item,
            "result_path": workspace_relative(result_path),
            "result_schema": {
                "changed_files": "array of workspace-relative product paths changed by the fix",
                "commit_sha": "commit created on codex/automation-route2048; empty only when blocked/failed",
                "fixed_source_queue_ids": "optional array of source queue ids fixed by this workorder",
                "blocked_source_queue_ids": "optional array of source queue ids intentionally left blocked",
                "needs_user": "boolean",
                "next_action": "merge_to_develop | ask_user | requeue_investigation | no_action",
                "recommendation": "fixed | ask_user | approval_required | more_investigation | no_action",
                "risk": "low | medium | high | unknown",
                "session_id": "Codex worker session id if known; empty string allowed",
                "status": "fix_committed | fix_blocked | approval_required | needs_more_investigation | failed",
                "summary": "short Japanese or English summary",
                "user_message_ja": USER_MESSAGE_JA_SCHEMA,
                "verification": {
                    "already_run": "array of strings or compact JSON command evidence objects",
                    "suggested_commands": "array of strings or compact JSON command objects",
                },
                "workorder_id": item["id"],
            },
            "safety": {
                "allow_control_plane_result_write": True,
                "allow_product_edits": True,
                "allow_product_commit": True,
                "allowed_root": "codex-automation/.worktrees/route2048",
                "commit_branch": PRODUCT_WORKTREE_BRANCH,
                "result_write_path": workspace_relative(result_path),
                "forbidden": [
                    "auth/security/payments/billing/deploy/provider/DB/secret/dependency/destructive/broad-refactor/spec changes",
                    "Docker, migrations, deploy, provider state, push",
                    "editing apps/route2048 directly",
                ],
            },
        }
    if item.get("kind") == DECISION_WORKORDER_KIND:
        result_path = result_path_for_workorder_id(item["id"])
        return {
            "created_at": now_iso(),
            "id": item["id"],
            "kind": DECISION_WORKORDER_KIND,
            "display_name": item.get("display_name") or display_name_for_item(item),
            "owner_area": item["dispatch_owner_area"],
            "worker_lane": item.get("dispatch_worker_lane", ""),
            "conflict_key": item.get("conflict_key", ""),
            "allowed_paths": item.get("allowed_paths", []),
            "approval_gate_reasons": item.get("approval_gate_reasons", []),
            "queue_item": item,
            "result_path": workspace_relative(result_path),
            "result_schema": {
                "changed_files": "empty array for a decision-only explanation",
                "needs_user": "boolean",
                "next_action": "ask_user | close_candidate | requeue_investigation | no_action",
                "recommendation": "ask_user | approval_required | close_candidate | more_investigation | no_action",
                "risk": "low | medium | high | unknown",
                "session_id": "Codex worker session id if known; empty string allowed",
                "status": "approval_required | stale_or_invalid | needs_more_investigation | failed",
                "summary": "short Japanese or English summary",
                "user_message_ja": USER_MESSAGE_JA_SCHEMA,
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
                    "product/source edits",
                    "staging, commit, push",
                    "deploy, Docker, migrations, provider state, Auth0, secrets, dependency updates, destructive cleanup",
                ],
            },
        }

    result_path = result_path_for_workorder_id(item["id"])
    return {
        "created_at": now_iso(),
        "id": item["id"],
        "kind": "legacy_finding_revalidation",
        "display_name": item.get("display_name") or display_name_for_item(item),
        "owner_area": item["dispatch_owner_area"],
        "worker_lane": item.get("dispatch_worker_lane", ""),
        "conflict_key": item.get("conflict_key", ""),
        "allowed_paths": item.get("allowed_paths", []),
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
            "user_message_ja": USER_MESSAGE_JA_SCHEMA,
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
    test_base_ref = str(item.get("target_head") or config["target_branch"])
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
            f"Worker lane: {item.get('dispatch_worker_lane', default_worker_lane(RELEASE_OWNER_AREA))}",
            f"Conflict key: {item.get('conflict_key', WORKER_LANES_BY_ID[default_worker_lane(RELEASE_OWNER_AREA)]['conflict_key'])}",
            f"Source branch: {config['source_branch']}",
            f"Target branch / release ref: {config['target_branch']}",
            f"Expected source head: {item['source_head']}",
            "",
            "Hard gates:",
            "- This workorder permits staging release only. Do not run production release apply.",
            "- This thread must stay in the Codex App codex-automation project, but every deploy command must explicitly target `/Users/takatoshi/workspace` through deployctl_runner.py.",
            "- Do not run Docker service startup, DB migrations, destroy, Auth0 changes, secret changes, WAF blocking, provider destructive actions, manual git stage, push, or modify files outside the release/report result boundary.",
            "- Do not use repo-relative deployctl commands from codex-automation.",
            "- Before mutating anything, verify `develop...staging` has develop ahead and staging not ahead, and verify the canonical checkout is not currently on `staging`.",
            "- Canonical checkout dirty files do not block this release by themselves. They are excluded because release apply uses `--ref staging --isolated`; mention them as residual risk if present.",
            "- If branch/ref, deployctl, diff-plan, or smoke gates fail, do not deploy. Write a result JSON with status `staging_deploy_blocked`, needs_user true, and next_action `ask_user`.",
            "",
            "Staging release procedure:",
            f"1. Run `{branch_promote_command}` to fast-forward the staging ref without switching the editor checkout away from develop.",
            f"2. Run `{deploy_runner_command(env, 'validate')}`.",
            f"3. Run `{deploy_runner_command(env, 'state', 'doctor')}`.",
            f"4. Run `{deploy_runner_command(env, 'release', 'plan', '--ref', config['release_ref'])}`.",
            f"5. Run `{deploy_runner_command(env, 'release', 'diff-plan', '--ref', config['release_ref'])}` and stop if it reports blockers.",
            f"6. Run `{deploy_runner_command(env, 'release', 'apply', '--ref', config['release_ref'], '--test-base-ref', test_base_ref, '--isolated', '--yes')}`.",
            f"7. Run `{deploy_runner_command(env, 'test', 'smoke', '--base-url', config['base_url'])}`.",
            f"8. Run `{deploy_runner_command(env, 'test', 'live-smoke', '--base-url', config['base_url'], '--api-url', config['api_url'], '--payments-api-url', config['payments_api_url'], '--orchestrator-url', config['orchestrator_url'])}`.",
            "9. Write exactly one result JSON at the Result file path. Include command evidence, changed_files, risk, and residual risk.",
            "",
            "The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, verification, needs_user, risk, next_action.",
            USER_MESSAGE_JA_PROMPT_INSTRUCTION,
            "Use status `staging_deployed`, recommendation `deployed`, needs_user false, next_action `monitor` only after the release and smoke checks pass.",
            USER_MESSAGE_JA_FINAL_INSTRUCTION,
        ]
    )


def worker_prompt_for_workorder(item: dict[str, Any], workorder_path: Path) -> str:
    """Build a product-read-only worker prompt for a queued workorder."""

    if item.get("kind") == "staging_release":
        return release_worker_prompt_for_workorder(item, workorder_path)
    if item.get("kind") == MERGE_RESOLUTION_KIND:
        blockers = item.get("blockers") or item.get("integration_blockers") or []
        blocker_lines = [f"- {blocker}" for blocker in blockers] or ["- no blocker text was recorded; inspect workorder merge_context"]
        integration_paths = [f"- {path}" for path in item.get("integration_paths", [])] or ["- none recorded"]
        canonical_overlap = [f"- {path}" for path in item.get("canonical_dirty_overlap", [])] or ["- none recorded"]
        product_overlap = [f"- {path}" for path in item.get("integration_dirty_overlap", [])] or ["- none recorded"]
        return "\n".join(
            [
                f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
                "",
                "Run one route2048 merge-resolution workorder.",
                "",
                f"Workorder: {workspace_relative(workorder_path)}",
                f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
                f"Canonical checkout: {workspace_relative(CANONICAL_PRODUCT_ROOT)}",
                f"Automation product worktree: {workspace_relative(PRODUCT_ROOT)}",
                f"Source branch: {item.get('source_branch', 'develop')}",
                f"Product worktree branch: {PRODUCT_WORKTREE_BRANCH}",
                "",
                "Why this exists:",
                *blocker_lines,
                "",
                "Committed worker-change paths waiting for integration:",
                *integration_paths,
                "",
                "Canonical dirty overlap:",
                *canonical_overlap,
                "",
                "Automation worktree dirty overlap:",
                *product_overlap,
                "",
                "Instructions:",
                "- Read the workorder JSON first, especially merge_context.",
                "- Inspect both sides with explicit git commands: canonical dirty diff, automation worktree dirty diff, and automation commits ahead of the source branch.",
                "- If the overlap is small, local, and does not touch auth/security/payments/billing/deploy/provider/DB/migrations/secrets/dependencies/destructive cleanup/broad refactors/ambiguous UX, create the smallest merged result.",
                "- Prefer resolving by editing codex-automation/.worktrees/route2048 and committing on codex/automation-route2048 with explicit pathspecs. If preserving canonical dirty edits requires touching apps/route2048, edit only the overlapped files and stage/commit explicit paths only when it is clearly safe.",
                "- If the merge requires product/spec judgment or any approval-gated area, do not edit further. Write a blocked result that explains the exact choice needed in natural Japanese.",
                "- Run focused verification or at minimum git diff/status checks that prove the merge state is coherent.",
                "- Do not push, deploy, run Docker, run migrations, mutate provider state, touch secrets, or use git add .",
                "- Write exactly one result JSON file at the Result file path.",
                "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, commit_sha if committed, verification, needs_user, risk, next_action.",
                "- For a safe completed resolution use status `merge_resolved`, recommendation `merge_to_develop`, next_action `merge_to_develop`, needs_user false.",
                "- If blocked, use status `merge_blocked` or `approval_required`, recommendation `ask_user` or `approval_required`, next_action `ask_user`, needs_user true.",
                USER_MESSAGE_JA_PROMPT_INSTRUCTION,
                USER_MESSAGE_JA_FINAL_INSTRUCTION,
            ]
        )
    if item.get("kind") == APPROVAL_PACKAGE_WORKORDER_KIND:
        source_queue_ids = item.get("source_queue_ids") if isinstance(item.get("source_queue_ids"), list) else []
        source_proposal_ids = item.get("source_proposal_ids") if isinstance(item.get("source_proposal_ids"), list) else []
        source_dirty_groups = item.get("source_dirty_groups") if isinstance(item.get("source_dirty_groups"), list) else []
        source_dirty_paths = item.get("source_dirty_paths") if isinstance(item.get("source_dirty_paths"), list) else []
        package_items = item.get("approval_package_items") if isinstance(item.get("approval_package_items"), list) else []
        approval = item.get("approval") if isinstance(item.get("approval"), dict) else {}
        package_title = str(item.get("approval_package_title") or item.get("title") or "")
        source_lines = [f"- queue: {source_id}" for source_id in source_queue_ids] + [f"- proposal: {source_id}" for source_id in source_proposal_ids]
        source_lines.extend(f"- product dirty group: {group}" for group in source_dirty_groups)
        if not source_lines:
            source_lines = ["- source ids are recorded in the workorder JSON"]
        package_item_lines = [
            f"- {entry.get('title') or entry.get('id')}: {entry.get('summary', '')}"
            for entry in package_items[:MAX_APPROVAL_PACKAGE_ITEMS]
            if isinstance(entry, dict)
        ] or ["- See approval_package.items in the workorder JSON."]
        return "\n".join(
            [
                f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
                "",
                "Run one route2048 operator-approved package workorder.",
                "",
                f"Workorder: {workspace_relative(workorder_path)}",
                f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
                f"Approved package: {package_title}",
                f"Operator approval thread: {approval.get('thread_id', '')}",
                f"Operator approval message: {approval.get('message', '')}",
                f"Owner area: {item['dispatch_owner_area']}",
                f"Worker lane: {item.get('dispatch_worker_lane', '')}",
                f"Conflict key: {item.get('conflict_key', '')}",
                f"Product worktree: {workspace_relative(PRODUCT_ROOT)}",
                f"Commit branch: {PRODUCT_WORKTREE_BRANCH}",
                "",
                "Approved source items:",
                *source_lines,
                "",
                "Package summary:",
                *package_item_lines,
                "",
                "Instructions:",
                "- Read the workorder JSON first; it contains the exact operator-approved package and source item ids.",
                "- Continue only within the approved package scope. If the implementation expands beyond that package, stop and write a blocked result.",
                f"- Product dirty paths explicitly in scope: {', '.join(source_dirty_paths) if source_dirty_paths else 'none recorded'}.",
                "- If product dirty paths are in scope, first classify them, commit only the paths that are clearly within this package and safe under the approval, and leave unrelated or still-gated paths untouched with a blocked result.",
                "- Prefer reusing prior context from this same worker lane when the control plane resumes an existing worker thread.",
                "- Implement the smallest root-cause fix inside codex-automation/.worktrees/route2048 only.",
                "- If the package includes DB/migration, deploy/env, payments/billing, provider, or other approval-gated files, treat only the named package as approved; do not run migrations, deploy, mutate provider state, or touch secrets.",
                "- Run focused verification for the changed area. Broaden only when shared behavior changed.",
                "- Stage only explicit changed paths with git -C codex-automation/.worktrees/route2048 add -- <paths>; never use git add .",
                "- If an explicitly approved path is ignored/generated, use git -C codex-automation/.worktrees/route2048 add -f -- <that exact approved path>; never force-add unrelated ignored files.",
                "- Commit the fix on codex/automation-route2048 with a concise message and include this workorder id in the body.",
                "- Do not push, deploy, run Docker, run migrations, edit apps/route2048 directly, touch secrets, or mutate provider state.",
                "- Write exactly one result JSON file at the Result file path.",
                "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, verification, needs_user, risk, next_action, and commit_sha when committed.",
                "- For a successful fix use status `fix_committed`, recommendation `fixed`, next_action `merge_to_develop`, needs_user false, and include commit_sha plus changed_files.",
                "- If blocked, use status `fix_blocked` or `approval_required`, recommendation `ask_user` or `approval_required`, next_action `ask_user`, needs_user true.",
                USER_MESSAGE_JA_PROMPT_INSTRUCTION,
                USER_MESSAGE_JA_FINAL_INSTRUCTION,
            ]
        )
    if item.get("kind") == "discovery_scan":
        focus_lines = [f"- {focus}" for focus in item.get("focus", [])] or ["- current owner-area contract and likely drift points"]
        path_lines = [f"- {path}" for path in item.get("paths", [])] or ["- inspect only the relevant owner-area files"]
        known_lines = [f"- {title}" for title in item.get("known_problem_titles", [])] or ["- none"]
        return "\n".join(
            [
                f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
                "",
                "Run one route2048 control-plane discovery workorder as a product-read-only investigation.",
                "",
                f"Workorder: {workspace_relative(workorder_path)}",
                f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
                f"Owner area: {item['dispatch_owner_area']}",
                f"Worker lane: {item.get('dispatch_worker_lane', '')}",
                f"Conflict key: {item.get('conflict_key', '')}",
                f"Product worktree: {workspace_relative(PRODUCT_ROOT)}",
                "",
                "Discovery goal:",
                "- Look for new, concrete route2048 defects or contract drift that are not already represented by the known problem titles below.",
                "- Prefer evidence-backed issues with a local owner area and focused verification path.",
                "- Do not repeat legacy findings unless the current evidence materially changes the risk or scope.",
                "",
                "Focus:",
                *focus_lines,
                "",
                "Suggested read scope:",
                *path_lines,
                "",
                "Known problem titles to avoid duplicating:",
                *known_lines,
                "",
                "Instructions:",
                "- Read the workorder JSON first, then inspect only source, tests, docs, and reports needed for this owner area.",
                "- Do not edit product/source files, stage, commit, push, deploy, run Docker, run migrations, touch secrets, or mutate provider state.",
                "- Your only allowed write is exactly one result JSON file at the Result file path.",
                "- If you find a new problem that is small, local, low/medium risk, has focused verification, and does not require a product/security/auth/payments/deploy/DB/provider/dependency/secret/UX decision, use status `safe_fix_candidate`, recommendation `safe_fix_candidate`, next_action `fix_with_worker`, needs_user false.",
                "- If the new problem needs human judgment, explain it naturally for the operator and use status `discovery_findings`, recommendation `ask_user`, next_action `ask_user`, needs_user true.",
                "- If no new credible issue is found, use status `discovery_no_findings`, recommendation `no_action`, next_action `no_action`, needs_user false.",
                "- If more focused investigation is needed before a claim is credible, use status `needs_more_investigation`, recommendation `more_investigation`, next_action `requeue_investigation`.",
                "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, verification, needs_user, risk, next_action.",
                USER_MESSAGE_JA_PROMPT_INSTRUCTION,
                USER_MESSAGE_JA_FINAL_INSTRUCTION,
            ]
        )
    if item.get("kind") == APPROVAL_PACKAGE_WORKORDER_KIND:
        source_queue_ids = item.get("source_queue_ids") if isinstance(item.get("source_queue_ids"), list) else []
        source_proposal_ids = item.get("source_proposal_ids") if isinstance(item.get("source_proposal_ids"), list) else []
        source_dirty_groups = item.get("source_dirty_groups") if isinstance(item.get("source_dirty_groups"), list) else []
        source_dirty_paths = item.get("source_dirty_paths") if isinstance(item.get("source_dirty_paths"), list) else []
        package_items = item.get("approval_package_items") if isinstance(item.get("approval_package_items"), list) else []
        approval = item.get("approval") if isinstance(item.get("approval"), dict) else {}
        package_title = str(item.get("approval_package_title") or item.get("title") or "")
        source_lines = [f"- queue: {source_id}" for source_id in source_queue_ids] + [f"- proposal: {source_id}" for source_id in source_proposal_ids]
        source_lines.extend(f"- product dirty group: {group}" for group in source_dirty_groups)
        if not source_lines:
            source_lines = ["- source ids are recorded in the workorder JSON"]
        package_item_lines = [
            f"- {entry.get('title') or entry.get('id')}: {entry.get('summary', '')}"
            for entry in package_items[:MAX_APPROVAL_PACKAGE_ITEMS]
            if isinstance(entry, dict)
        ] or ["- See approval_package.items in the workorder JSON."]
        return "\n".join(
            [
                f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
                "",
                "Run one route2048 operator-approved package workorder.",
                "",
                f"Workorder: {workspace_relative(workorder_path)}",
                f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
                f"Approved package: {package_title}",
                f"Operator approval thread: {approval.get('thread_id', '')}",
                f"Operator approval message: {approval.get('message', '')}",
                f"Owner area: {item['dispatch_owner_area']}",
                f"Worker lane: {item.get('dispatch_worker_lane', '')}",
                f"Conflict key: {item.get('conflict_key', '')}",
                f"Product worktree: {workspace_relative(PRODUCT_ROOT)}",
                f"Commit branch: {PRODUCT_WORKTREE_BRANCH}",
                "",
                "Approved source items:",
                *source_lines,
                "",
                "Package summary:",
                *package_item_lines,
                "",
                "Instructions:",
                "- Read the workorder JSON first; it contains the exact operator-approved package and source item ids.",
                "- Continue only within the approved package scope. If the implementation expands beyond that package, stop and write a blocked result.",
                f"- Product dirty paths explicitly in scope: {', '.join(source_dirty_paths) if source_dirty_paths else 'none recorded'}.",
                "- If product dirty paths are in scope, first classify them, commit only the paths that are clearly within this package and safe under the approval, and leave unrelated or still-gated paths untouched with a blocked result.",
                "- Prefer reusing prior context from this same worker lane when the control plane resumes an existing worker thread.",
                "- Implement the smallest root-cause fix inside codex-automation/.worktrees/route2048 only.",
                "- If the package includes DB/migration, deploy/env, payments/billing, provider, or other approval-gated files, treat only the named package as approved; do not run migrations, deploy, mutate provider state, or touch secrets.",
                "- Run focused verification for the changed area. Broaden only when shared behavior changed.",
                "- Stage only explicit changed paths with git -C codex-automation/.worktrees/route2048 add -- <paths>; never use git add .",
                "- Commit the fix on codex/automation-route2048 with a concise message and include this workorder id in the body.",
                "- Do not push, deploy, run Docker, run migrations, edit apps/route2048 directly, touch secrets, or mutate provider state.",
                "- Write exactly one result JSON file at the Result file path.",
                "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, verification, needs_user, risk, next_action, and commit_sha when committed.",
                "- For a successful fix use status `fix_committed`, recommendation `fixed`, next_action `merge_to_develop`, needs_user false, and include commit_sha plus changed_files.",
                "- If blocked, use status `fix_blocked` or `approval_required`, recommendation `ask_user` or `approval_required`, next_action `ask_user`, needs_user true.",
                USER_MESSAGE_JA_PROMPT_INSTRUCTION,
                USER_MESSAGE_JA_FINAL_INSTRUCTION,
            ]
        )
    if item.get("kind") == "legacy_finding_fix":
        findings = item.get("findings") if isinstance(item.get("findings"), list) else []
        if not findings:
            findings = [{"id": item.get("source_queue_id", ""), "source_path": item.get("source_path", ""), "title": item.get("title", "")}]
        finding_lines = [
            f"- {finding.get('id', '')}: {finding.get('title', '')} ({finding.get('source_path', '')})"
            for finding in findings
        ]
        return "\n".join(
            [
                f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
                "",
                "Run one route2048 control-plane fix workorder.",
                "",
                f"Workorder: {workspace_relative(workorder_path)}",
                f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
                f"Title: {item['title']}",
                f"Owner area: {item['dispatch_owner_area']}",
                f"Worker lane: {item.get('dispatch_worker_lane', '')}",
                f"Conflict key: {item.get('conflict_key', '')}",
                f"Product worktree: {workspace_relative(PRODUCT_ROOT)}",
                f"Commit branch: {PRODUCT_WORKTREE_BRANCH}",
                "",
                "Findings in this workorder:",
                *finding_lines,
                "",
                "Instructions:",
                "- Read the workorder JSON, every listed finding file, and the synced review summaries.",
                "- Implement the smallest root-cause fix inside codex-automation/.worktrees/route2048 only.",
                "- If the workorder contains multiple findings, fix them in one commit only when they truly share the same lane, root cause, and focused verification. Otherwise fix the safe subset and report the rest as blocked.",
                "- Stay within the owner-area boundary. If the fix touches auth, security, payments, billing, deploy/provider state, DB schema/migration, secrets, dependency updates, destructive cleanup, broad refactors, cross-service behavior, or ambiguous product/UX specification, stop and write a blocked result.",
                "- Run focused verification for the changed area. Broaden only when shared behavior changed.",
                "- Stage only explicit changed paths with git -C codex-automation/.worktrees/route2048 add -- <paths>; never use git add .",
                "- Commit the fix on codex/automation-route2048 with a concise message and include the workorder id in the body.",
                "- Do not push, deploy, run Docker, run migrations, edit apps/route2048 directly, touch secrets, or mutate provider state.",
                "- Write exactly one result JSON file at the Result file path.",
                "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, verification, needs_user, risk, next_action, and commit_sha when committed.",
                "- For a successful fix use status `fix_committed`, recommendation `fixed`, next_action `merge_to_develop`, needs_user false, and include commit_sha plus changed_files.",
                "- If blocked, use status `fix_blocked` or `approval_required`, recommendation `ask_user` or `approval_required`, next_action `ask_user`, needs_user true.",
                USER_MESSAGE_JA_PROMPT_INSTRUCTION,
                USER_MESSAGE_JA_FINAL_INSTRUCTION,
            ]
        )
    if item.get("kind") == DECISION_WORKORDER_KIND:
        reason_lines = [f"- {reason}" for reason in item.get("approval_gate_reasons", [])] or ["- approval-gated by control-plane policy"]
        return "\n".join(
            [
                f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
                "",
                "Run one route2048 decision workorder as a read-only operator explanation.",
                "",
                f"Workorder: {workspace_relative(workorder_path)}",
                f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
                f"Finding: {item['source_path']}",
                f"Title: {item['title']}",
                f"Owner area: {item['dispatch_owner_area']}",
                f"Worker lane: {item.get('dispatch_worker_lane', '')}",
                f"Conflict key: {item.get('conflict_key', '')}",
                "",
                "Why this needs a human decision:",
                *reason_lines,
                "",
                "Instructions:",
                "- Read the workorder JSON and the finding file.",
                "- Read only the minimal source, tests, docs, or reports needed to explain the decision clearly.",
                "- Do not edit product/source files, stage, commit, push, deploy, run Docker, run migrations, touch secrets, or mutate provider state.",
                "- Explain the issue in natural Japanese for the operator. Avoid rigid headings; make it easy to decide from this Codex App worker thread.",
                "- Describe the concrete decision you need from the operator, and a recommended safe next step if one is obvious.",
                "- If the finding is still plausible and needs judgment, use status `approval_required`, recommendation `ask_user` or `approval_required`, next_action `ask_user`, needs_user true.",
                "- If the finding is clearly stale or invalid, use status `stale_or_invalid`, recommendation `close_candidate`, next_action `close_candidate`, needs_user false.",
                "- If more focused investigation is needed before the operator can decide, use status `needs_more_investigation`, recommendation `more_investigation`, next_action `requeue_investigation`.",
                "- Write exactly one result JSON file at the Result file path. That control-plane result file is the only allowed write.",
                "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, verification, needs_user, risk, next_action.",
                USER_MESSAGE_JA_PROMPT_INSTRUCTION,
                USER_MESSAGE_JA_FINAL_INSTRUCTION,
            ]
        )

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
            f"Worker lane: {item.get('dispatch_worker_lane', '')}",
            f"Conflict key: {item.get('conflict_key', '')}",
            "",
            "Instructions:",
            "- Read the workorder JSON and the finding file.",
            "- Read only the source or test files needed to decide whether the finding is still valid.",
            "- Do not edit product/source files, stage, commit, push, deploy, run Docker, run migrations, touch secrets, or mutate provider state.",
            "- Write exactly one result JSON file at the Result file path. That control-plane result file is the only allowed write.",
            "- If the finding looks approval-gated or ambiguous, stop and say what approval or decision is needed.",
            "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, verification, needs_user, risk, next_action.",
            USER_MESSAGE_JA_PROMPT_INSTRUCTION,
            USER_MESSAGE_JA_FINAL_INSTRUCTION,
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
            f"Worker lane: {item.get('dispatch_worker_lane', default_worker_lane(RELEASE_OWNER_AREA))}",
            f"Conflict key: {item.get('conflict_key', WORKER_LANES_BY_ID[default_worker_lane(RELEASE_OWNER_AREA)]['conflict_key'])}",
            f"Source branch: {item.get('source_branch', 'develop')}",
            f"Target branch / release ref: {item.get('target_branch', 'staging')}",
            "",
            "Instructions:",
            "- Reuse prior context from this same release worker thread.",
            "- Do not retry deploy work unless the missing result requires only reading command evidence already produced.",
            "- Do not run production release apply, Docker service startup, migrations, destroy, Auth0 changes, secret changes, WAF blocking, push, or provider destructive actions.",
            "- Write exactly one result JSON at the Result file path.",
            "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, verification, needs_user, risk, next_action.",
            USER_MESSAGE_JA_PROMPT_INSTRUCTION,
            USER_MESSAGE_JA_FINAL_INSTRUCTION,
        ]
    )


def worker_result_request_prompt(item: dict[str, Any], workorder_path: Path) -> str:
    """Build a prompt asking an existing worker to write its missing result."""

    if item.get("kind") == "staging_release":
        return release_result_request_prompt(item, workorder_path)
    if item.get("kind") == MERGE_RESOLUTION_KIND:
        return "\n".join(
            [
                f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
                "",
                "Continue this route2048 merge-resolution workorder only far enough to write the missing result JSON.",
                "",
                f"Workorder: {workspace_relative(workorder_path)}",
                f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
                f"Canonical checkout: {workspace_relative(CANONICAL_PRODUCT_ROOT)}",
                f"Automation product worktree: {workspace_relative(PRODUCT_ROOT)}",
                "",
                "Instructions:",
                "- Reuse prior context from this same merge-resolution worker thread.",
                "- Do not start a broad new merge attempt unless the result cannot be written from existing evidence.",
                "- Do not push, deploy, run Docker, run migrations, touch secrets, mutate provider state, or use git add .",
                "- Write exactly one result JSON at the Result file path.",
                "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, commit_sha if committed, verification, needs_user, risk, next_action.",
                USER_MESSAGE_JA_PROMPT_INSTRUCTION,
                USER_MESSAGE_JA_FINAL_INSTRUCTION,
            ]
        )
    if item.get("kind") == "discovery_scan":
        return "\n".join(
            [
                f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
                "",
                "Continue this route2048 discovery workorder only far enough to write the missing result JSON.",
                "",
                f"Workorder: {workspace_relative(workorder_path)}",
                f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
                f"Owner area: {item['dispatch_owner_area']}",
                f"Worker lane: {item.get('dispatch_worker_lane', '')}",
                f"Conflict key: {item.get('conflict_key', '')}",
                "",
                "Instructions:",
                "- Reuse prior context from this same worker thread.",
                "- Do not start a broad new investigation unless the result cannot be written from existing evidence.",
                "- Do not edit product/source files, stage, commit, push, deploy, run Docker, run migrations, touch secrets, or mutate provider state.",
                "- Your only allowed write is exactly one result JSON file at the Result file path.",
                "- Use status `discovery_findings` when you found new credible issues, or `discovery_no_findings` when you did not.",
                "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, verification, needs_user, risk, next_action.",
                USER_MESSAGE_JA_PROMPT_INSTRUCTION,
                USER_MESSAGE_JA_FINAL_INSTRUCTION,
            ]
        )
    if item.get("kind") == "legacy_finding_fix":
        return "\n".join(
            [
                f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
                "",
                "Continue this route2048 fix workorder only far enough to write the missing result JSON.",
                "",
                f"Workorder: {workspace_relative(workorder_path)}",
                f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
                f"Finding: {item['source_path']}",
                f"Title: {item['title']}",
                f"Owner area: {item['dispatch_owner_area']}",
                f"Worker lane: {item.get('dispatch_worker_lane', '')}",
                f"Conflict key: {item.get('conflict_key', '')}",
                "",
                "Instructions:",
                "- Reuse prior context from this same worker thread.",
                "- Do not start a new fix attempt unless the result cannot be written from existing evidence.",
                "- Do not push, deploy, run Docker, run migrations, touch secrets, mutate provider state, or edit apps/route2048 directly.",
                "- Write exactly one result JSON at the Result file path.",
                "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, commit_sha if committed, verification, needs_user, risk, next_action.",
                USER_MESSAGE_JA_PROMPT_INSTRUCTION,
                USER_MESSAGE_JA_FINAL_INSTRUCTION,
            ]
        )
    if item.get("kind") == APPROVAL_PACKAGE_WORKORDER_KIND:
        return "\n".join(
            [
                f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
                "",
                "Continue this route2048 operator-approved package workorder only far enough to write the missing result JSON.",
                "",
                f"Workorder: {workspace_relative(workorder_path)}",
                f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
                f"Approved package: {item.get('approval_package_title', item.get('title', ''))}",
                f"Owner area: {item['dispatch_owner_area']}",
                f"Worker lane: {item.get('dispatch_worker_lane', '')}",
                f"Conflict key: {item.get('conflict_key', '')}",
                "",
                "Instructions:",
                "- Reuse prior context from this same worker thread.",
                "- Do not start a new broad fix attempt unless the result cannot be written from existing evidence.",
                "- Do not push, deploy, run Docker, run migrations, touch secrets, mutate provider state, or edit apps/route2048 directly.",
                "- Write exactly one result JSON at the Result file path.",
                "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, commit_sha if committed, verification, needs_user, risk, next_action.",
                USER_MESSAGE_JA_PROMPT_INSTRUCTION,
                USER_MESSAGE_JA_FINAL_INSTRUCTION,
            ]
        )
    if item.get("kind") == DECISION_WORKORDER_KIND:
        return "\n".join(
            [
                f"Thread title: {item.get('display_name') or display_name_for_item(item)}",
                "",
                "Continue this route2048 decision workorder only far enough to write the missing result JSON.",
                "",
                f"Workorder: {workspace_relative(workorder_path)}",
                f"Result file: {workspace_relative(result_path_for_workorder_id(item['id']))}",
                f"Finding: {item['source_path']}",
                f"Title: {item['title']}",
                f"Owner area: {item['dispatch_owner_area']}",
                f"Worker lane: {item.get('dispatch_worker_lane', '')}",
                f"Conflict key: {item.get('conflict_key', '')}",
                "",
                "Instructions:",
                "- Reuse prior context from this same worker thread.",
                "- Do not edit product/source files, stage, commit, push, deploy, run Docker, run migrations, touch secrets, or mutate provider state.",
                "- Write exactly one result JSON at the Result file path.",
                "- If this still needs the operator, use status `approval_required`, recommendation `ask_user` or `approval_required`, next_action `ask_user`, needs_user true.",
                "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, verification, needs_user, risk, next_action.",
                USER_MESSAGE_JA_PROMPT_INSTRUCTION,
                USER_MESSAGE_JA_FINAL_INSTRUCTION,
            ]
        )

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
            f"Worker lane: {item.get('dispatch_worker_lane', '')}",
            f"Conflict key: {item.get('conflict_key', '')}",
            "",
            "Instructions:",
            "- Read the workorder JSON and the finding file.",
            "- Reuse any prior investigation context in this same worker thread when available.",
            "- Read only the source or test files needed to decide whether the finding is still valid.",
            "- Do not edit product/source files, stage, commit, push, deploy, run Docker, run migrations, touch secrets, or mutate provider state.",
            "- Your only allowed write is exactly one result JSON file at the Result file path.",
            "- The result JSON must include: workorder_id, session_id if known, status, recommendation, summary, user_message_ja, changed_files, verification, needs_user, risk, next_action.",
            USER_MESSAGE_JA_PROMPT_INSTRUCTION,
            USER_MESSAGE_JA_FINAL_INSTRUCTION,
        ]
    )


def report_path(slug: str) -> Path:
    """Return a dated control-plane report path."""

    if not RUNTIME_REPORTS_ENABLED:
        return runtime_report_reference_path()
    normalized_slug = slug.removesuffix(".md")
    return dated_child(REPORTS_ROOT, f"{run_timestamp()}-{normalized_slug}.md")


def write_run_report(action: str, item: dict[str, Any] | None, dispatch_result: dict[str, Any] | None, notes: list[str]) -> Path:
    """Write a concise control-plane run report."""

    if not RUNTIME_REPORTS_ENABLED:
        return runtime_report_reference_path()
    path = report_path("control-plane-run.md")
    operator_message = control_plane_operator_message(action, item, dispatch_result)
    lines = [
        "# Control Plane Run",
        "",
        f"Date: {now_iso()}",
        f"Action: {action}",
        "",
    ]
    if operator_message:
        lines.extend(["## Operator Message", "", operator_message, ""])
    lines.extend(format_digest_markdown(build_control_plane_digest()))
    lines.append("")
    lines.extend(["## Item", ""])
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
                f"- runner_status: {dispatch_result.get('runner_status', '')}",
                f"- worker_start_state: {dispatch_result.get('worker_start_state', '')}",
                f"- workorder_id: {dispatch_result.get('dispatch', {}).get('workorder_id', '')}",
            ]
        )
    else:
        lines.append("- none")
    lines.extend(["", "## Notes", ""])
    lines.extend(f"- {note}" for note in notes)
    write_text(path, "\n".join(lines) + "\n")
    return path


def action_result_summary(result: dict[str, Any]) -> str:
    """Return a compact human-readable summary for a control-plane action result."""

    action = str(result.get("action") or "unknown")
    if action == "housekeeping":
        cleanup = result.get("cleanup") or {}
        result_update = result.get("result_update") or {}
        return (
            "worker housekeeping を実行しました: "
            f"archive {cleanup.get('applied_count', 0)} 件、"
            f"古い result 更新依頼 {result_update.get('request_count', 0)} 件。"
        )
    if action == "worker_sync":
        sync = result.get("sync") or {}
        return f"worker result を {len(sync.get('synced') or [])} 件取り込みました。"
    if action == "worker_cleanup":
        return f"worker thread を {result.get('applied_count', 0)} 件整理し、archive候補 {result.get('candidate_count', 0)} 件を確認しました。"
    if action == "worker_infra_failed":
        item = result.get("selected_item") or {}
        return f"worker runner の作業前/完了前失敗を {item.get('failure_count', 0)} 件検出しました。"
    if action == "request_worker_result":
        item = result.get("selected_item") or {}
        return f"worker に result JSON の書き出しを依頼しました: {item.get('title') or item.get('id') or '-'}"
    if action == "request_worker_result_update":
        item = result.get("selected_item") or {}
        return f"worker に古い result JSON の更新を依頼しました: {item.get('title') or item.get('id') or '-'}"
    if action == "operator_approval_dispatch":
        item = result.get("selected_item") or {}
        return f"承認済みpackageを worker に渡しました: {item.get('approval_package_title') or item.get('title') or item.get('id') or '-'}"
    if action == "operator_approval_waiting":
        item = result.get("selected_item") or {}
        return f"承認済みpackageは worker 完了待ちです: {item.get('approval_package_title') or item.get('title') or item.get('id') or '-'}"
    if action == "canonical_auto_commit":
        auto_commit = result.get("auto_commit") or {}
        commits = auto_commit.get("commits") or []
        would_commit_count = int(auto_commit.get("would_commit_count") or auto_commit_group_count(auto_commit))
        if not commits and would_commit_count:
            return f"canonical checkout の未コミット変更を {would_commit_count} group commit する予定です。"
        return f"canonical checkout の未コミット変更を {len(commits)} 件 commit しました。"
    if action == "product_worktree_auto_commit":
        auto_commit = result.get("auto_commit") or {}
        commits = auto_commit.get("commits") or []
        would_commit_count = int(auto_commit.get("would_commit_count") or auto_commit_group_count(auto_commit))
        if not commits and would_commit_count:
            return f"automation product worktree の未コミット変更を {would_commit_count} group commit する予定です。"
        return f"automation product worktree の未コミット変更を {len(commits)} 件 commit しました。"
    if action == "product_worktree_sync":
        sync = result.get("sync") or {}
        after = str(sync.get("after_product_head") or "")[:12]
        return f"automation product worktree を develop に同期しました: {after or '-'}"
    if action == "product_worktree_integrate":
        item = result.get("selected_item") or {}
        return f"worker commit を develop に統合しました: {str(item.get('source_head') or '')[:12] or '-'}"
    if action == "dispatch_merge_resolution":
        item = result.get("selected_item") or {}
        return f"重なった変更の統合調査 worker を起動しました: {item.get('title') or item.get('id') or '-'}"
    if action == "product_worktree_merge_resolution_waiting":
        item = result.get("selected_item") or {}
        return f"重なった変更は merge-resolution worker の完了待ちです: {item.get('title') or item.get('id') or '-'}"
    if action == "dispatch_release":
        item = result.get("selected_item") or {}
        runner_status = str(result.get("worker_run_status") or (result.get("dispatch") or {}).get("runner_status") or "")
        if runner_status == WORKER_NETWORK_PREFLIGHT_FAILED:
            return f"staging release worker は起動せず、network preflight で停止しました: {item.get('title') or item.get('id') or '-'}"
        return f"staging release worker runner を予約しました: {item.get('title') or item.get('id') or '-'}"
    if action == "dispatch_batch":
        return f"調査または修正 worker runner を {result.get('dispatch_count', 0)} 件予約しました。"
    if action == "queue_and_dispatch_discovery":
        item = result.get("selected_item") or {}
        return f"新規探索 worker runner を予約しました: {item.get('title') or item.get('id') or '-'}"
    if action == "queue_and_dispatch_decision":
        item = result.get("selected_item") or {}
        return f"判断待ち finding を worker runner に予約しました: {item.get('title') or item.get('id') or '-'}"
    if action == "approval_needed":
        return f"判断待ち item が {approval_needed_count()} 件あります。"
    if action == "no_op":
        return "新しく進められる作業はありませんでした。"
    item = result.get("selected_item") or {}
    title = item.get("title") or item.get("id") or "-"
    return f"{action}: {title}"


def gmail_summary_from_notification(notification: dict[str, Any] | None) -> dict[str, Any]:
    """Return the authoritative top-level Gmail delivery summary for operator output."""

    notification = notification or {}
    delivery = notification.get("delivery") if isinstance(notification.get("delivery"), dict) else {}
    delivery_status = str(notification.get("delivery_status") or delivery.get("status") or "unknown")
    error = str(notification.get("error") or delivery.get("error") or "")
    message_id = str(notification.get("message_id") or delivery.get("message_id") or "")
    reason = str(notification.get("reason") or delivery.get("reason") or "")
    thread_id = str(notification.get("thread_id") or delivery.get("thread_id") or "")
    sent = bool(notification.get("sent") or (delivery_status == "sent" and message_id))
    return {
        "delivery_status": delivery_status,
        "deduped": bool(notification.get("deduped")),
        "error": error,
        "message_id": message_id,
        "previous_message_id": str(notification.get("previous_message_id") or ""),
        "previous_sent_at": str(notification.get("previous_sent_at") or ""),
        "reason": reason,
        "send_requested": bool(notification.get("send_requested")),
        "sent": sent,
        "sent_at": str(notification.get("sent_at") or ""),
        "subject": str(notification.get("subject") or ""),
        "thread_id": thread_id,
    }


def gmail_summary_line(summary: dict[str, Any] | None) -> str:
    """Return one truthful Gmail line for Codex App messages."""

    if not summary:
        return ""
    status = str(summary.get("delivery_status") or "unknown")
    message_id = str(summary.get("message_id") or "")
    if summary.get("sent"):
        suffix = f" message_id={message_id}" if message_id else ""
        return f"Gmail: 送信済み{suffix}"
    if status == "deduped":
        suffix = f" message_id={message_id}" if message_id else ""
        return f"Gmail: 同一通知済みのため再送なし{suffix}"
    if status == "skipped":
        return "Gmail: 通知する新しい状態がないため送信なし"
    if status == "dry_run":
        return "Gmail: previewのみ、実送信なし"
    if status == "send_returned_without_message_id":
        return "Gmail: 送信APIは戻りましたが message_id 未確認"
    if status == "failed":
        reason = str(summary.get("error") or summary.get("reason") or "").strip()
        suffix = f": {reason[:180]}" if reason else ""
        return f"Gmail: 送信失敗{suffix}"
    return f"Gmail: {status}"


def write_multi_action_report(actions: list[dict[str, Any]], notes: list[str]) -> Path:
    """Write one summary report for a multi-action heartbeat run."""

    if not RUNTIME_REPORTS_ENABLED:
        return runtime_report_reference_path()
    path = report_path("control-plane-multi-action-run.md")
    lines = [
        "# Control Plane Multi-action Run",
        "",
        f"Date: {now_iso()}",
        f"Actions: {len(actions)}",
        "",
        "## Operator Message",
        "",
        control_plane_operator_message("multi_action", {"actions": actions}, None),
        "",
        *format_digest_markdown(build_control_plane_digest()),
        "",
        "## Actions",
        "",
    ]
    for index, result in enumerate(actions, start=1):
        item = result.get("selected_item") or {}
        lines.extend(
            [
                f"### {index}. {result.get('action', 'unknown')}",
                "",
                f"- summary: {action_result_summary(result)}",
                f"- mutated: {result.get('mutated', False)}",
                f"- report: {result.get('report_path') or '-'}",
                f"- item: {item.get('title') or item.get('id') or '-'}",
                f"- session_id: {result.get('session_id') or '-'}",
                "",
            ]
        )
        if result.get("dispatches"):
            lines.extend(["Dispatches:", ""])
            for dispatch in result["dispatches"]:
                dispatch_item = dispatch.get("selected_item") or {}
                lines.append(
                    f"- {dispatch.get('action')}: {dispatch_item.get('title') or dispatch_item.get('id') or '-'}"
                    f" / session {dispatch.get('session_id') or '-'}"
                    f" / runner_status {dispatch.get('worker_run_status') or dispatch.get('runner_status') or '-'}"
                    f" / start_state {dispatch.get('worker_start_state') or '-'}"
                )
            lines.append("")
    lines.extend(["## Notes", ""])
    if notes:
        lines.extend(f"- {note}" for note in notes)
    else:
        lines.append("- none")
    write_text(path, "\n".join(lines) + "\n")
    return path


def write_auto_commit_report(path: Path, status: dict[str, Any], result: dict[str, Any]) -> Path:
    """Write a report for auto-commit work."""

    if not RUNTIME_REPORTS_ENABLED:
        return runtime_report_reference_path()
    root_label = str(status.get("root_label") or "canonical checkout")
    root_path = str(status.get("repo_root") or status.get("canonical_product_root") or status.get("product_root") or "")
    lines = [
        "# Route2048 Auto Commit",
        "",
        f"Date: {now_iso()}",
        f"Root label: {root_label}",
        f"Root: {root_path}",
        f"Branch: {status.get('current_branch', '')}",
        f"Before head: {status.get('current_head', '')}",
        "",
        "## Commits",
        "",
    ]
    commits = result.get("commits") or []
    if commits:
        for commit in commits:
            lines.extend(
                [
                    f"- group: {commit.get('group', '')}",
                    f"  commit: {commit.get('commit', '')}",
                    f"  paths: {', '.join(commit.get('paths') or [])}",
                ]
            )
    else:
        lines.append("- none")
    skipped_groups = result.get("skipped_groups") or []
    lines.extend(["", "## Skipped Groups", ""])
    if skipped_groups:
        for item in skipped_groups:
            lines.append(f"- {item.get('group', '')}: {item.get('reason', '')}: {item.get('message', '')}")
            if item.get("auto_fixed_paths"):
                lines.append(f"  auto_fixed_paths: {', '.join(item.get('auto_fixed_paths') or [])}")
    else:
        lines.append("- none")
    blocked_entries = status.get("blocked_entries") or []
    lines.extend(["", "## Blocked Entries", ""])
    if blocked_entries:
        for entry in blocked_entries:
            lines.append(f"- {entry.get('path', '')}: {entry.get('reason', '')}")
    else:
        lines.append("- none")
    execution_gated_entries = status.get("execution_gated_entries") or []
    lines.extend(["", "## Execution-Gated Entries", ""])
    if execution_gated_entries:
        for entry in execution_gated_entries:
            lines.append(f"- {entry.get('path', '')}: {entry.get('execution_gate_reason', '')}")
    else:
        lines.append("- none")
    lines.extend(
        [
            "",
            "## Verification",
            "",
            "- git add used explicit pathspecs only",
            "- git diff --cached --check ran before each commit",
            "- staged added-line secret scan ran before each commit",
            "- auth, payments, dependency, DB migration, deploy, and provider execution gates remain active after commit",
            "- downstream worker/release gates are still required before deploy or migration execution",
        ]
    )
    write_text(path, "\n".join(lines) + "\n")
    return path


def write_product_integration_report(action: str, item: dict[str, Any], result: dict[str, Any]) -> Path:
    """Write a report for automation product worktree integration."""

    if not RUNTIME_REPORTS_ENABLED:
        return runtime_report_reference_path()
    path = report_path("product-worktree-integration.md")
    lines = [
        "# Product Worktree Integration",
        "",
        f"Date: {now_iso()}",
        f"Action: {action}",
        "",
        "## Item",
        "",
        f"- id: {item.get('id', '')}",
        f"- title: {item.get('title', '')}",
        f"- source_branch: {item.get('source_branch', '')}",
        f"- before_source_head: {result.get('before_source_head', '')}",
        f"- before_product_head: {result.get('before_product_head', '')}",
        f"- after_source_head: {result.get('after_source_head', '')}",
        f"- after_product_head: {result.get('after_product_head', '')}",
        "",
        "## Git Output",
        "",
        f"- rebase: {result.get('rebase_output') or '-'}",
        f"- merge: {result.get('merge_output') or '-'}",
        "",
        "## Safety Gate",
        "",
        f"- integration_paths: {', '.join(result.get('integration_paths') or []) or '-'}",
        f"- canonical_dirty_files_allowed: {', '.join(result.get('canonical_dirty_files_allowed') or []) or '-'}",
    ]
    write_text(path, "\n".join(lines) + "\n")
    return path


def dispatch_queue_item(item: dict[str, Any], args: argparse.Namespace, *, action: str, notes: list[str]) -> dict[str, Any]:
    """Write a workorder, dispatch it to a worker, update queue state, and notify."""

    item = enrich_item_worker_routing(dict(item))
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

    queue[item_index].update(
        {
            "allowed_paths": item.get("allowed_paths", []),
            "conflict_key": item["conflict_key"],
            "dispatch_owner_area": item["dispatch_owner_area"],
            "dispatch_worker_lane": item["dispatch_worker_lane"],
            "display_name": item.get("display_name") or display_name_for_item(item),
            "lane_label": item.get("lane_label", ""),
        }
    )
    item = queue[item_index]
    workorder = build_workorder(item)
    prompt = worker_prompt_for_workorder(item, workorder_path)
    allow_product_commit = item.get("kind") in {"legacy_finding_fix", APPROVAL_PACKAGE_WORKORDER_KIND}
    allow_merge_resolution = item.get("kind") == MERGE_RESOLUTION_KIND
    write_json(workorder_path, workorder)
    timeout_seconds = args.timeout_seconds
    if item.get("kind") == "staging_release":
        timeout_seconds = max(timeout_seconds, 7200)
    dispatch_args = argparse.Namespace(
        allow_merge_resolution=allow_merge_resolution,
        allow_product_commit=allow_product_commit,
        allow_staging_release=item.get("kind") == "staging_release",
        approval_policy=args.approval_policy,
        display_name=item.get("display_name") or display_name_for_item(item),
        dry_run=False,
        no_reuse=False,
        conflict_key=item["conflict_key"],
        owner_area=item["dispatch_owner_area"],
        prompt=prompt,
        sandbox=args.sandbox,
        timeout_seconds=timeout_seconds,
        wait_workers=args.wait_workers,
        worker_lane=item["dispatch_worker_lane"],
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

    if not dispatch_result.get("ok", True):
        updated_item = queue[item_index]
        updated_item["attempts"] = int(updated_item.get("attempts", 0)) + 1
        updated_item["conflict_key"] = item["conflict_key"]
        updated_item["dispatch_worker_lane"] = item["dispatch_worker_lane"]
        updated_item["display_name"] = dispatch_result["display_name"]
        updated_item["reused_existing_worker"] = dispatch_result["reused_existing_worker"]
        updated_item["session_id"] = dispatch_result.get("session_id", "")
        updated_item["status"] = "needs_user"
        updated_item["updated_at"] = now_iso()
        updated_item["worker_run_status"] = dispatch_result.get("runner_status", WORKER_NETWORK_PREFLIGHT_FAILED)
        updated_item["worker_start_state"] = dispatch_result.get("worker_start_state", WORKER_NETWORK_PREFLIGHT_FAILED)
        updated_item["worker_network_preflight"] = dispatch_result.get("dispatch", {}).get("network_preflight", {})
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
            "dispatch": dispatch_result,
            "notification": notification,
            "report_path": workspace_relative(report),
            "selected_item": updated_item,
            "session_id": dispatch_result.get("session_id", ""),
            "worker_run_status": dispatch_result.get("runner_status", ""),
            "worker_start_state": dispatch_result.get("worker_start_state", ""),
        }

    updated_item = queue[item_index]
    updated_item["attempts"] = int(updated_item.get("attempts", 0)) + 1
    updated_item["conflict_key"] = item["conflict_key"]
    updated_item["dispatched_at"] = now_iso()
    updated_item["dispatch_worker_lane"] = item["dispatch_worker_lane"]
    updated_item["display_name"] = dispatch_result["display_name"]
    updated_item["reused_existing_worker"] = dispatch_result["reused_existing_worker"]
    updated_item["session_id"] = dispatch_result["session_id"]
    updated_item["status"] = "dispatched"
    updated_item["updated_at"] = now_iso()
    updated_item["worker_run_status"] = dispatch_result.get("runner_status", "completed")
    updated_item["worker_start_state"] = dispatch_result.get("worker_start_state", "")
    updated_item["worker_run_id"] = dispatch_result.get("dispatch", {}).get("runner_run_id", "")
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
        "worker_run_status": dispatch_result.get("runner_status", ""),
        "worker_start_state": dispatch_result.get("worker_start_state", ""),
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
    if status in {"fix_committed", "merge_resolved"} or recommendation in {"fixed", "merge_to_develop"}:
        return "merge_to_develop"
    if status in {"approval_required", "merge_blocked"} or recommendation in {"approval_required", "ask_user"}:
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
        item = sanitize_worker_result_text(item, redact_unknown_absolute=False)
        if item.startswith("/") or item.startswith("file://"):
            raise SystemExit(f"worker result field `{field}` must use workspace-relative paths or commands")
        result.append(item)
    return result


def verify_jsonable_value(value: Any, *, field: str) -> Any:
    """Validate a worker result evidence value without flattening it."""

    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        value = sanitize_worker_result_text(value, redact_unknown_absolute=True)
        if value.startswith("file://"):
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
    commit_sha = str(payload.get("commit_sha") or "").strip()
    if commit_sha:
        normalized["commit_sha"] = commit_sha
    if not normalized["summary"]:
        raise SystemExit("worker result field `summary` is required")
    user_message_ja = str(payload.get("user_message_ja") or "").strip()
    if user_message_ja:
        normalized["user_message_ja"] = user_message_ja
    return normalized


def result_paths_for_sync(args: argparse.Namespace) -> list[Path]:
    """Resolve result files selected by worker-sync."""

    result_files = getattr(args, "result_files", None)
    if result_files:
        return [resolve_control_path(str(result_file)) for result_file in result_files]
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


def unsynced_result_paths(queue: list[dict[str, Any]]) -> list[Path]:
    """Return worker result paths that still need state sync."""

    paths: list[Path] = []
    workers = load_workers()
    backfill_worker_sessions_from_runner_results(workers)
    for path in sorted(WORKORDERS_ROOT.glob("*.result.json")):
        try:
            result = normalize_worker_result(read_json(path))
        except (OSError, json.JSONDecodeError, SystemExit):
            continue
        result = backfill_result_session_id_from_worker(result, workers)
        item_index = find_queue_item_index(queue, result["workorder_id"])
        if item_index is None:
            paths.append(path)
            continue
        if queue[item_index].get("result_digest") != result_digest(result) and not queue_result_core_matches(
            queue[item_index],
            result,
            path,
        ):
            paths.append(path)
    return paths


def queue_result_core_matches(item: dict[str, Any], result: dict[str, Any], result_path: Path) -> bool:
    """Return whether a queue item already reflects the meaningful result fields."""

    if item.get("worker_infra_error") or item.get("worker_result_invalid_digest"):
        return False
    if not item.get("result_status"):
        return False
    path_value = str(item.get("result_path") or "")
    if path_value and path_value != workspace_relative(result_path):
        return False
    checks = {
        "result_status": result["status"],
        "result_summary": result["summary"],
        "risk": result["risk"],
    }
    for field, expected in checks.items():
        if str(item.get(field) or "") != str(expected or ""):
            return False
    if result.get("user_message_ja") and str(item.get("result_user_message_ja") or "") != str(result["user_message_ja"]):
        return False
    if result.get("session_id") and str(item.get("session_id") or "") != str(result["session_id"]):
        return False
    return True


def clear_worker_infra_failure_fields(item: dict[str, Any]) -> None:
    """Remove stale worker infrastructure failure metadata after a valid result sync."""

    for key in (
        "worker_failure_phase",
        "worker_infra_error",
        "worker_infra_failed_at",
        "worker_infra_reported_at",
        "worker_result_invalid_digest",
        "worker_result_invalid_path",
    ):
        item.pop(key, None)


def raw_worker_result_workorder_id(path: Path) -> str:
    """Return the best-effort workorder id from a result file that may be invalid."""

    try:
        payload = read_json(path)
    except Exception:
        return path.name.removesuffix(".result.json")
    if isinstance(payload, dict):
        value = str(payload.get("workorder_id") or "").strip()
        if value:
            return value
    return path.name.removesuffix(".result.json")


def raw_file_digest(path: Path) -> str:
    """Return a digest for any local file contents."""

    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def invalid_worker_result_records(queue: list[dict[str, Any]], *, limit: int = 8) -> list[dict[str, Any]]:
    """Return invalid worker result files that have not already been reported."""

    records: list[dict[str, Any]] = []
    for path in sorted(WORKORDERS_ROOT.glob("*.result.json")):
        try:
            normalize_worker_result(read_json(path))
            continue
        except SystemExit as exc:
            error = str(exc)
        except (OSError, json.JSONDecodeError) as exc:
            error = f"worker result JSON is unreadable: {exc}"
        digest = raw_file_digest(path)
        workorder_id = raw_worker_result_workorder_id(path)
        item_index = find_queue_item_index(queue, workorder_id)
        item = queue[item_index] if item_index is not None else {}
        if item.get("worker_result_invalid_digest") == digest and item.get("worker_infra_reported_at"):
            continue
        records.append(
            {
                "digest": digest,
                "error": error,
                "path": workspace_relative(path),
                "queue_index": item_index,
                "title": item.get("title") or item.get("display_name") or workorder_id,
                "workorder_id": workorder_id,
            }
        )
        if len(records) >= limit:
            break
    return records


def mark_invalid_worker_results_reported(queue: list[dict[str, Any]], records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mark invalid worker result files as infrastructure failures in the queue."""

    reported: list[dict[str, Any]] = []
    now = now_iso()
    for record in records:
        index = record.get("queue_index")
        if not isinstance(index, int) or index < 0 or index >= len(queue):
            continue
        item = queue[index]
        item["status"] = "worker_infra_failed"
        item["needs_user"] = False
        item["next_action"] = "retry_worker"
        item["recommendation"] = "retry_worker"
        item["updated_at"] = now
        item["worker_failure_phase"] = "invalid_worker_result"
        item["worker_infra_error"] = str(record["error"])[:2000]
        item["worker_infra_failed_at"] = item.get("worker_infra_failed_at") or now
        item["worker_infra_reported_at"] = now
        item["worker_result_invalid_digest"] = record["digest"]
        item["worker_result_invalid_path"] = record["path"]
        reported.append(item)
    return reported


def next_unsynced_result_path(queue: list[dict[str, Any]]) -> Path | None:
    """Return the first worker result path that still needs state sync."""

    paths = unsynced_result_paths(queue)
    return paths[0] if paths else None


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

    if not RUNTIME_REPORTS_ENABLED:
        return runtime_report_reference_path()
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
            message = str(item.get("result_user_message_ja") or "").strip()
            if message:
                lines.append(f"  user_message_ja: {message}")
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


def worker_sync_notification_item(sync_payload: dict[str, Any]) -> dict[str, Any] | None:
    """Return a human-facing notification item for one or many synced results."""

    synced = sync_payload.get("synced") or []
    if not synced:
        return None
    if len(synced) == 1:
        return synced[0]

    needs_user_count = len([item for item in synced if item.get("queue_status") == "needs_user"])
    committed_count = len([item for item in synced if item.get("queue_status") == "commit_ready"])
    close_count = len([item for item in synced if item.get("queue_status") == "close_candidate"])
    reviewed_count = len([item for item in synced if item.get("queue_status") == "reviewed"])
    digest = compact_digest("|".join(str(item.get("result_digest") or item.get("workorder_id") or "") for item in synced))
    lines = [
        f"worker result を {len(synced)} 件まとめて取り込みました。",
    ]
    if needs_user_count:
        lines.append(f"人間の判断が必要なものが {needs_user_count} 件あります。")
    if committed_count:
        lines.append(f"worktree 統合待ちの修正結果が {committed_count} 件あります。")
    if reviewed_count:
        lines.append(f"自動修正候補として扱えるものが {reviewed_count} 件あります。")
    if close_count:
        lines.append(f"閉じられそうな候補が {close_count} 件あります。")
    lines.append("詳細は control-plane の判断 digest に反映しています。")
    return {
        "display_name": "route2048 / control-plane / worker result sync",
        "id": f"worker-sync-batch-{digest}",
        "kind": "worker_sync_batch",
        "queue_status": "needs_user" if needs_user_count else "synced",
        "result_digest": digest,
        "result_user_message_ja": "\n".join(lines),
        "synced_count": len(synced),
        "title": f"Worker result sync batch ({len(synced)})",
    }


def worker_sync(args: argparse.Namespace) -> dict[str, Any]:
    """Sync worker-written result JSON files into queue and workorder state."""

    queue = read_queue()
    workers = load_workers()
    workers_changed = backfill_worker_sessions_from_runner_results(workers)
    paths = result_paths_for_sync(args)
    synced: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    missing: list[str] = []
    for path in paths:
        if not path.exists():
            missing.append(workspace_relative(path))
            continue
        try:
            result = normalize_worker_result(read_json(path), expected_workorder_id=args.workorder_id)
        except SystemExit as exc:
            skipped.append(
                {
                    "path": workspace_relative(path),
                    "reason": "invalid_result_schema",
                    "error": str(exc),
                }
            )
            continue
        except (OSError, json.JSONDecodeError) as exc:
            skipped.append(
                {
                    "path": workspace_relative(path),
                    "reason": "invalid_result_json",
                    "error": str(exc),
                }
            )
            continue
        result = backfill_result_session_id_from_worker(result, workers)
        validate_sync_result_path(path, result["workorder_id"], dry_run=args.dry_run)
        digest = result_digest(result)
        item_index = find_queue_item_index(queue, result["workorder_id"])
        if item_index is None:
            skipped.append({"workorder_id": result["workorder_id"], "reason": "queue item not found"})
            continue
        item = queue[item_index]
        if item.get("result_digest") == digest and not args.force_sync:
            if not args.dry_run:
                workers_changed = reconcile_worker_waiting_state(queue, workers) or workers_changed
            skipped.append({"workorder_id": result["workorder_id"], "reason": "same result already synced"})
            continue
        if queue_result_core_matches(item, result, path) and not args.force_sync:
            if not args.dry_run:
                workers_changed = reconcile_worker_waiting_state(queue, workers) or workers_changed
            skipped.append({"workorder_id": result["workorder_id"], "reason": "same result already synced by core fields"})
            continue
        queue_status = queue_status_for_result(result)
        effective_needs_user = result["needs_user"]
        effective_next_action = result["next_action"]
        effective_recommendation = result["recommendation"]
        if item.get("readonly_revalidation_only") and (
            result["status"] == "safe_fix_candidate"
            or result["recommendation"] in {"fix_with_worker", "safe_fix_candidate"}
            or result["next_action"] == "fix_with_worker"
        ):
            queue_status = "needs_user"
            effective_needs_user = True
            effective_next_action = "ask_user"
            effective_recommendation = "ask_user"
        synced_at = now_iso()
        updated_item = dict(item)
        updated_item.update(
            {
                "needs_user": effective_needs_user,
                "next_action": effective_next_action,
                "recommendation": effective_recommendation,
                "result_commit_sha": result.get("commit_sha", ""),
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
        if item.get("readonly_revalidation_only") and effective_needs_user and not result["needs_user"]:
            updated_item["review_gate_reason"] = "read_only_revalidation_approval_does_not_allow_autonomous_fix"
        clear_worker_infra_failure_fields(updated_item)
        if result.get("user_message_ja"):
            updated_item["result_user_message_ja"] = result["user_message_ja"]
        if result["session_id"]:
            updated_item["session_id"] = result["session_id"]
        if not args.dry_run:
            queue[item_index] = updated_item
            update_workorder_with_result(result["workorder_id"], result, path, synced_at)
            worker, dispatch = find_worker_dispatch_by_workorder(workers, result["workorder_id"])
            if worker:
                before_worker = json.dumps(worker, ensure_ascii=False, sort_keys=True)
                worker["last_result_digest"] = digest
                worker["last_result_path"] = workspace_relative(path)
                worker["last_result_status"] = result["status"]
                worker["last_result_synced_at"] = synced_at
                worker["last_result_workorder_id"] = result["workorder_id"]
                if result["session_id"]:
                    worker["session_id"] = result["session_id"]
                if dispatch:
                    dispatch["needs_user"] = effective_needs_user
                    dispatch["queue_status"] = queue_status
                    dispatch["result_digest"] = digest
                    dispatch["result_path"] = workspace_relative(path)
                    dispatch["result_status"] = result["status"]
                    dispatch["result_synced_at"] = synced_at
                if queue_status == "needs_user":
                    mark_worker_waiting_for_user(worker, workorder_id=result["workorder_id"], item=updated_item, synced_at=synced_at)
                else:
                    release_worker_from_waiting_if_resolved(worker, result["workorder_id"])
                workers_changed = before_worker != json.dumps(worker, ensure_ascii=False, sort_keys=True) or workers_changed
        synced.append(
            {
                "display_name": updated_item.get("display_name") or display_name_for_item(updated_item),
                "kind": updated_item.get("kind", ""),
                "needs_user": effective_needs_user,
                "next_action": effective_next_action,
                "queue_status": queue_status,
                "recommendation": effective_recommendation,
                "commit_sha": result.get("commit_sha", ""),
                "result_digest": digest,
                "result_path": workspace_relative(path),
                "result_status": result["status"],
                "result_summary": result["summary"],
                "result_user_message_ja": result.get("user_message_ja", ""),
                "risk": result["risk"],
                "workorder_id": result["workorder_id"],
            }
        )
    report = None
    if not args.dry_run and synced:
        workers_changed = reconcile_worker_waiting_state(queue, workers) or workers_changed
        write_queue(queue)
    if not args.dry_run and workers_changed:
        write_json(WORKERS_PATH, workers)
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

    if multi_action_is_idle_digest(action, item):
        parts = ["multi_action_idle_digest", *digest_fingerprint_payload(build_control_plane_digest())]
        return hashlib.sha256("\n".join(str(part) for part in parts).encode("utf-8")).hexdigest()
    if item:
        parts = [action, item.get("id", ""), item.get("status", ""), item.get("session_id", ""), item.get("display_name", "")]
        if action == "worker_sync":
            parts.append(item.get("result_digest", ""))
    else:
        parts = [action, str(approval_needed_count())]
    return hashlib.sha256("\n".join(str(part) for part in parts).encode("utf-8")).hexdigest()


def notification_sent(fingerprint: str) -> bool:
    """Return whether a notification fingerprint was already delivered."""

    entry = notification_state().get("sent", {}).get(fingerprint)
    return isinstance(entry, dict) and bool(entry.get("sent_at"))


def notification_sent_entry(fingerprint: str) -> dict[str, Any]:
    """Return the previous delivered notification entry for a fingerprint."""

    entry = notification_state().get("sent", {}).get(fingerprint)
    return entry if isinstance(entry, dict) else {}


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


def approval_needed_count(queue: list[dict[str, Any]] | None = None) -> int:
    """Count approval-gated legacy finding proposals that lack a decision thread."""

    proposals = build_legacy_import_proposals(read_legacy_findings())
    approval_proposals = [proposal for proposal in proposals if proposal["bucket"] == "approval_needed"]
    if queue is None:
        queue = read_queue() if QUEUE_PATH.exists() else []
    return len([proposal for proposal in approval_proposals if not proposal_has_queue_item(queue, proposal)])


def notification_subject(action: str, item: dict[str, Any] | None, dispatch_result: dict[str, Any] | None) -> str:
    """Return a phone-friendly Gmail subject."""

    if multi_action_is_idle_digest(action, item):
        digest = build_control_plane_digest()
        counts = digest.get("counts") or {}
        return f"[route2048自動化] 判断待ち: worker {counts.get('waiting_queue_items', 0)}件 / legacy {counts.get('approval_needed_legacy', 0)}件"
    if action == "multi_action":
        action_count = len((item or {}).get("actions") or [])
        return f"[route2048自動化] まとめ: {action_count}件進行"
    if action == "canonical_auto_commit" and item:
        return f"[route2048自動化] auto-commit完了: {item.get('commit_count', 0)}件"
    if action == "product_worktree_auto_commit" and item:
        return f"[route2048自動化] worktree commit完了: {item.get('commit_count', 0)}件"
    if action == "product_worktree_integrate" and item:
        return f"[route2048自動化] develop統合完了: {str(item.get('source_head', ''))[:12]}"
    if action == "product_worktree_sync" and item:
        return f"[route2048自動化] worktree更新: {str(item.get('source_head', ''))[:12]}"
    if action == "product_worktree_sync_blocked":
        return "[route2048自動化] worktree更新保留: 要確認"
    if action == "worker_sync" and item:
        if item.get("kind") == "worker_sync_batch":
            count = int(item.get("synced_count") or 0)
            if item.get("queue_status") == "needs_user":
                return f"[route2048自動化] worker結果 {count}件: 判断あり"
            return f"[route2048自動化] worker結果 {count}件取り込み"
        display_name = item.get("display_name") or item.get("workorder_id") or "worker result"
        if item.get("kind") == "staging_release" or str(item.get("workorder_id", "")).startswith("release-staging-"):
            if item.get("queue_status") == "deployed":
                return f"[route2048自動化] staging deploy完了: {display_name}"
            return f"[route2048自動化] staging deploy結果: {display_name}"
        if item.get("queue_status") == "needs_user":
            return f"[route2048自動化] 判断待ち: {display_name}"
        return f"[route2048自動化] worker結果: {display_name}"
    if action == "worker_cleanup" and item:
        return f"[route2048自動化] worker整理: archive {item.get('applied_count', 0)}件"
    if action == "worker_infra_failed" and item:
        return f"[route2048自動化] worker実行基盤エラー: {item.get('failure_count', 0)}件"
    if action == "operator_approval_dispatch" and item:
        label = compact_display_fragment(str(item.get("approval_package_title") or item.get("title") or "判断package"), limit=64)
        return f"[route2048自動化] 承認packageをworkerへ: {label}"
    if action == "operator_approval_waiting" and item:
        label = compact_display_fragment(str(item.get("approval_package_title") or item.get("title") or "判断package"), limit=64)
        return f"[route2048自動化] 承認packageは進行中: {label}"
    if action == "release_candidate" and item:
        return f"[route2048自動化] staging deploy候補: {item.get('source_head', '')[:12]}"
    if action == "release_blocked" and item:
        return f"[route2048自動化] staging deploy保留: {item.get('source_head', '')[:12] or '要確認'}"
    if action == "approval_needed":
        return f"[route2048自動化] 判断待ち: {approval_needed_count()}件 / 安全作業は分離中"
    if action == "failed":
        return "[route2048自動化] 失敗: run-once / 要確認"
    if item and dispatch_result:
        label = compact_display_fragment(str(item.get("title") or item.get("display_name") or item.get("id") or "worker task"), limit=64)
        if action == "request_worker_result":
            return f"[route2048自動化] 結果書き出しを依頼: {label}"
        if action == "dispatch_merge_resolution":
            return f"[route2048自動化] 統合調査を予約: {label}"
        if action == "dispatch_release":
            return f"[route2048自動化] staging deploy worker予約: {label}"
        if action == "queue_and_dispatch_decision":
            return f"[route2048自動化] 判断用worker予約: {label}"
        if dispatch_result.get("reused_existing_worker"):
            return f"[route2048自動化] 調査を継続依頼: {label}"
        return f"[route2048自動化] 調査worker予約: {label}"
    return "[route2048自動化] 待機中: 自動対象なし"


def worker_result_user_message(item: dict[str, Any]) -> str:
    """Return the human-facing worker result text, preferring LLM-written prose."""

    message = str(item.get("result_user_message_ja") or "").strip()
    if message:
        return message
    return str(item.get("result_summary") or "worker からの自然文メッセージはまだありません。").strip()


def short_human_text(value: str, *, limit: int = 180) -> str:
    """Return compact one-line human text for digests."""

    text = re.sub(r"\s+", " ", value.replace("`", "")).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def queue_issue_summary(item: dict[str, Any]) -> str:
    """Return a natural digest line for a queue item."""

    title = str(item.get("title") or item.get("display_name") or item.get("id") or "untitled")
    owner = str(item.get("dispatch_owner_area") or item.get("owner_area") or "unknown")
    status = str(item.get("result_status") or item.get("status") or "")
    prefix = f"{title} ({owner})"
    message = str(item.get("result_user_message_ja") or "").strip()
    if message:
        return f"{prefix}: {short_human_text(message)}"
    if status in {"still_valid", "approval_required"}:
        return f"{prefix}: workerは、この問題が現在も残っていて人間の判断が必要だと見ています。"
    if status == "staging_deploy_blocked":
        return f"{prefix}: staging deploy は外部状態確認または release gate で止まっています。"
    if status in {"stale_or_invalid", "discovery_no_findings"}:
        return f"{prefix}: workerは、現時点では閉じる候補だと見ています。"
    message = str(item.get("result_summary") or item.get("summary") or "").strip()
    if message:
        return f"{prefix}: {short_human_text(message)}"
    return f"{prefix}: {status or 'details pending'}"


def proposal_issue_summary(proposal: dict[str, Any]) -> str:
    """Return a natural digest line for a legacy proposal."""

    title = str(proposal.get("title") or proposal.get("id") or "untitled")
    owner = normalized_owner_area(str(proposal.get("owner_area") or "unknown"))
    priority = str(proposal.get("priority") or "")
    severity = str(proposal.get("severity") or "")
    return f"{title} ({owner}, {priority}/{severity})"


def state_payload() -> dict[str, Any]:
    """Read control-plane state as a mutable JSON object."""

    if not STATE_PATH.exists():
        return {}
    payload = read_json(STATE_PATH)
    if not isinstance(payload, dict):
        raise SystemExit("state.json must be a JSON object")
    return payload


def write_state_payload(payload: dict[str, Any]) -> None:
    """Write control-plane state with an updated timestamp."""

    payload["updated_at"] = now_iso()
    write_json(STATE_PATH, payload)


def approval_candidate_from_proposal(proposal: dict[str, Any]) -> dict[str, Any]:
    """Return a queue-like candidate for an unqueued approval-gated legacy proposal."""

    candidate = dict(proposal)
    candidate.update(
        {
            "decision_surface": "control_plane",
            "kind": "legacy_approval_proposal",
            "needs_user": True,
            "next_action": "ask_user",
            "queue_status": "not_queued",
            "recommendation": "ask_user",
            "result_status": "approval_required",
            "status": "approval_required",
            "source_proposal_id": proposal.get("id", ""),
        }
    )
    enrich_item_worker_routing(candidate)
    candidate["display_name"] = display_name_for_item(candidate)
    return candidate


def approval_candidate_items(
    queue: list[dict[str, Any]],
    unqueued_approval_proposals: list[dict[str, Any]],
    product_dirty_candidates: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return all operator-decision candidates that should be package summarized."""

    candidates: list[dict[str, Any]] = []
    thread_cache: dict[str, dict[str, Any] | None] = {}
    for item in queue:
        if item.get("status") != "needs_user":
            continue
        if queue_item_is_stale_decision(item, thread_cache=thread_cache):
            continue
        if item.get("approved_package_id") or item.get("operator_decision_status") == "approved":
            continue
        routed = enrich_item_worker_routing(dict(item))
        routed["queue_status"] = item.get("status")
        candidates.append(routed)
    candidates.extend(approval_candidate_from_proposal(proposal) for proposal in unqueued_approval_proposals)
    candidates.extend(product_dirty_candidates or [])
    return candidates


def approval_package_family(item: dict[str, Any]) -> str:
    """Return the human decision package family for a candidate item."""

    routed = enrich_item_worker_routing(dict(item))
    text = " ".join(
        str(value or "")
        for value in [
            routed.get("id"),
            routed.get("title"),
            routed.get("summary"),
            routed.get("source_path"),
            routed.get("result_summary"),
            routed.get("result_user_message_ja"),
            " ".join(routed.get("changed_files") or []) if isinstance(routed.get("changed_files"), list) else "",
        ]
    ).lower()
    if "llm_accounting_outbox" in text or "llm accounting outbox" in text or ("accounting" in text and "outbox" in text):
        return "main/llm-accounting-outbox"
    if "client/src-tauri" in text or "tauri" in text or "native shell" in text or "android" in text or "ios" in text:
        return "client/native-shell"
    if "shared-engine" in text:
        return "deploy/shared-engine"
    if str(routed.get("kind") or "") == "staging_release" or str(routed.get("id") or "").startswith("release-staging-"):
        return "release/staging"
    if "payment" in text or "billing" in text or "stripe" in text or "plan catalog" in text:
        return "payments/plan-billing"
    if "agent_runtime" in text or "agent runtime" in text or "worker_dispatch" in text:
        return "main/agent-runtime"
    if "quota" in text or "usage" in text or "entitlement" in text:
        return "main/quota-usage"
    lane_key = item_routing_key(routed)
    if lane_key in APPROVAL_PACKAGE_LABELS:
        return lane_key
    if "chat" in text or "artifact" in text:
        return "main/chat-artifacts"
    return lane_key


def approval_package_title(package_key: str, items: list[dict[str, Any]]) -> str:
    """Return a concise package title."""

    if package_key in APPROVAL_PACKAGE_LABELS:
        return APPROVAL_PACKAGE_LABELS[package_key]
    lane = lane_by_id(str(items[0].get("dispatch_worker_lane") or "")) if items else None
    if lane and lane.get("label"):
        return str(lane["label"]).title()
    return package_key.replace("/", " / ").replace("-", " ")


def approval_package_lane(package_key: str, fallback_item: dict[str, Any]) -> dict[str, Any]:
    """Return the worker lane that should own a package."""

    explicit_lane_id = APPROVAL_PACKAGE_LANE_BY_KEY.get(package_key)
    if explicit_lane_id:
        lane = lane_by_id(explicit_lane_id)
        if lane:
            return lane
    for lane in WORKER_LANES:
        if str(lane.get("conflict_key") or "") == package_key:
            return lane
    return select_worker_lane(str(fallback_item.get("dispatch_owner_area") or fallback_item.get("owner_area") or "unknown"), fallback_item)


def approval_package_recommendation(items: list[dict[str, Any]]) -> str:
    """Return a compact operator-facing recommendation for a package."""

    text = " ".join(
        str(value or "")
        for item in items
        for value in [
            item.get("title"),
            item.get("summary"),
            item.get("source_path"),
            item.get("result_summary"),
            item.get("result_user_message_ja"),
            item.get("risk"),
        ]
    ).lower()
    if any(term in text for term in ("db", "migration", "schema", "deploy", "provider", "secret", "auth", "security", "payment", "billing")):
        return "承認すると専用 worker に範囲限定で続行させます。DB/deploy/provider/secret などは承認範囲外に広がる場合は再停止します。"
    return "承認すると該当 worker lane にまとめて続行させます。"


def approval_package_match_terms(package_key: str, title: str, items: list[dict[str, Any]]) -> list[str]:
    """Return terms a natural-language operator reply may use to name a package."""

    terms: list[str] = [package_key, package_key.replace("/", " "), title]
    for item in items:
        for value in [
            item.get("id"),
            item.get("title"),
            item.get("source_path"),
            item.get("source_dirty_group"),
            item.get("dispatch_worker_lane"),
            item.get("conflict_key"),
        ]:
            text = str(value or "").strip()
            if text:
                terms.append(text)
                terms.extend(part for part in re.split(r"[/_.:\s-]+", text) if len(part) >= 5)
        source_dirty_paths = item.get("source_dirty_paths") if isinstance(item.get("source_dirty_paths"), list) else []
        for path in source_dirty_paths:
            text = str(path or "").strip()
            if text:
                terms.append(text)
    normalized: list[str] = []
    seen: set[str] = set()
    for term in terms:
        cleaned = re.sub(r"\s+", " ", str(term).lower()).strip()
        if len(cleaned) < 4 or cleaned in seen:
            continue
        seen.add(cleaned)
        normalized.append(cleaned)
    return normalized


def build_approval_packages(
    queue: list[dict[str, Any]] | None = None,
    unqueued_approval_proposals: list[dict[str, Any]] | None = None,
    product_dirty_candidates: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Group raw human-decision items into compact approval packages."""

    queue = read_queue() if queue is None else queue
    if unqueued_approval_proposals is None:
        proposals = build_legacy_import_proposals(read_legacy_findings())
        unqueued_approval_proposals = [
            proposal
            for proposal in proposals
            if proposal.get("bucket") == "approval_needed" and not proposal_has_queue_item(queue, proposal)
        ]
    if product_dirty_candidates is None:
        product_dirty_candidates = product_worktree_dirty_approval_candidates()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in approval_candidate_items(queue, unqueued_approval_proposals, product_dirty_candidates):
        grouped.setdefault(approval_package_family(item), []).append(item)

    packages: list[dict[str, Any]] = []
    for package_key, items in grouped.items():
        items.sort(key=lambda item: (str(item.get("priority") or "P9"), str(item.get("severity") or ""), str(item.get("id") or "")))
        first = enrich_item_worker_routing(dict(items[0]))
        package_lane = approval_package_lane(package_key, first)
        title = approval_package_title(package_key, items)
        item_ids = [str(item.get("id") or item.get("source_proposal_id") or "") for item in items if item.get("id") or item.get("source_proposal_id")]
        source_queue_ids = [
            str(item.get("id"))
            for item in items
            if item.get("kind") not in {"legacy_approval_proposal", PRODUCT_DIRTY_PACKAGE_ITEM_KIND} and item.get("id")
        ]
        source_proposal_ids = [str(item.get("source_proposal_id") or item.get("id")) for item in items if item.get("kind") == "legacy_approval_proposal"]
        source_dirty_groups = [str(item.get("source_dirty_group")) for item in items if item.get("kind") == PRODUCT_DIRTY_PACKAGE_ITEM_KIND and item.get("source_dirty_group")]
        source_dirty_paths = sorted(
            {
                str(path)
                for item in items
                if item.get("kind") == PRODUCT_DIRTY_PACKAGE_ITEM_KIND
                for path in item.get("source_dirty_paths", [])
                if path
            }
        )
        package_id = f"approval-package-{compact_digest(package_key + '|' + '|'.join(sorted(item_ids)))}"
        preview_items = [
            {
                "id": item.get("id"),
                "kind": item.get("kind"),
                "changed_files": item.get("changed_files", []),
                "source_dirty_group": item.get("source_dirty_group", ""),
                "source_dirty_paths": item.get("source_dirty_paths", []),
                "source_path": item.get("source_path"),
                "status": item.get("result_status") or item.get("status"),
                "summary": queue_issue_summary(item) if item.get("kind") != "legacy_approval_proposal" else proposal_issue_summary(item),
                "title": item.get("title") or item.get("id"),
            }
            for item in items[:MAX_APPROVAL_PACKAGE_ITEMS]
        ]
        packages.append(
            {
                "conflict_key": str(package_lane.get("conflict_key") or package_lane.get("id") or item_routing_key(first)),
                "decision_surface": "control_plane",
                "dispatch_owner_area": package_lane.get("owner_area"),
                "dispatch_worker_lane": package_lane.get("id"),
                "id": package_id,
                "item_count": len(items),
                "items": preview_items,
                "items_omitted": max(0, len(items) - len(preview_items)),
                "key": package_key,
                "match_terms": approval_package_match_terms(package_key, title, items),
                "owner_area": package_lane.get("owner_area"),
                "recommendation": approval_package_recommendation(items),
                "source_dirty_groups": source_dirty_groups,
                "source_dirty_paths": source_dirty_paths,
                "source_proposal_ids": source_proposal_ids,
                "source_queue_ids": source_queue_ids,
                "summary": f"{title}: {len(items)}件を同じ判断単位としてまとめています。",
                "title": title,
            }
        )
    packages.sort(
        key=lambda package: (
            0 if package.get("source_dirty_paths") else 1,
            -len(package.get("source_dirty_paths") or []),
            -int(package.get("item_count") or 0),
            str(package.get("title") or ""),
        )
    )
    for index, package in enumerate(packages, start=1):
        package["display_index"] = index
    return packages


def operator_thread_ids_from_state() -> list[str]:
    """Return known control/development thread ids that may contain operator decisions."""

    state = state_payload()
    control_thread = state.get("control_thread") if isinstance(state.get("control_thread"), dict) else {}
    ids = [
        str(control_thread.get("runtime_thread_id") or ""),
        str(control_thread.get("development_thread_id") or ""),
        *sorted(PROTECTED_THREAD_IDS),
    ]
    return [thread_id for thread_id in dict.fromkeys(ids) if thread_id]


def operator_thread_records() -> list[dict[str, Any]]:
    """Return Codex thread records that are allowed to carry control-plane decisions."""

    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for thread_id in operator_thread_ids_from_state():
        record = read_codex_thread_record(thread_id)
        if record and str(record.get("id") or "") not in seen:
            records.append(record)
            seen.add(str(record.get("id") or ""))
    for record in recent_codex_thread_records(limit=80):
        thread_id = str(record.get("id") or "")
        if thread_id in seen:
            continue
        title = str(record.get("title") or record.get("preview") or "")
        if "route2048 / control-plane" in title and "worker:" not in title:
            records.append(record)
            seen.add(thread_id)
    return records


def operator_user_messages() -> list[dict[str, Any]]:
    """Return recent user messages from operator control threads with stable digests."""

    messages: list[dict[str, Any]] = []
    for record in operator_thread_records():
        thread_id = str(record.get("id") or "")
        thread_messages = rollout_messages(record, max_messages=120)
        for index, message in enumerate(thread_messages):
            if message.get("role") != "user":
                continue
            text = str(message.get("text") or "").strip()
            if not text:
                continue
            digest = compact_digest(f"{thread_id}|{index}|{text}")
            context = thread_messages[max(0, index - 6) : index + 1]
            messages.append(
                {
                    "context": context,
                    "digest": digest,
                    "text": text,
                    "thread_id": thread_id,
                }
            )
    return messages[-120:]


def operator_decision_state() -> dict[str, Any]:
    """Return persisted operator-decision scan state."""

    state = state_payload()
    section = state.get("operator_decisions")
    if not isinstance(section, dict):
        return {"processed_message_digests": []}
    if not isinstance(section.get("processed_message_digests"), list):
        section["processed_message_digests"] = []
    return section


def approval_package_judge_card(package: dict[str, Any]) -> dict[str, Any]:
    """Return a compact package card for the LLM operator-decision judge."""

    item_cards = []
    for item in package.get("items") or []:
        if not isinstance(item, dict):
            continue
        item_cards.append(
            {
                "id": str(item.get("id") or "")[:160],
                "kind": str(item.get("kind") or "")[:80],
                "summary": str(item.get("summary") or item.get("title") or item.get("message") or "")[:500],
            }
        )
        if len(item_cards) >= 8:
            break
    return {
        "display_index": package.get("display_index"),
        "dispatch_worker_lane": package.get("dispatch_worker_lane", ""),
        "id": str(package.get("id") or ""),
        "key": str(package.get("key") or ""),
        "owner_area": str(package.get("owner_area") or ""),
        "recommendation": str(package.get("recommendation") or "")[:1200],
        "source_dirty_groups": list(package.get("source_dirty_groups") or [])[:12],
        "source_dirty_paths": list(package.get("source_dirty_paths") or [])[:24],
        "source_proposal_ids": list(package.get("source_proposal_ids") or [])[:12],
        "source_queue_ids": list(package.get("source_queue_ids") or [])[:12],
        "title": str(package.get("title") or ""),
        "items": item_cards,
    }


def operator_message_judge_card(message: dict[str, Any]) -> dict[str, Any]:
    """Return a compact message card with enough context for semantic approval routing."""

    context_cards = []
    for item in message.get("context") or []:
        if not isinstance(item, dict):
            continue
        context_cards.append(
            {
                "role": str(item.get("role") or ""),
                "text": str(item.get("text") or "")[-1800:],
            }
        )
    return {
        "context": context_cards[-7:],
        "digest": str(message.get("digest") or ""),
        "latest_user_message": str(message.get("text") or "")[-3000:],
        "thread_id": str(message.get("thread_id") or ""),
    }


def operator_decision_judge_cache_key(messages: list[dict[str, Any]], packages: list[dict[str, Any]]) -> str:
    """Return a stable cache key for a message/package decision batch."""

    payload = {
        "messages": [str(message.get("digest") or "") for message in messages],
        "packages": [
            {
                "id": str(package.get("id") or ""),
                "key": str(package.get("key") or ""),
                "title": str(package.get("title") or ""),
            }
            for package in packages
        ],
        "version": OPERATOR_DECISION_JUDGE_VERSION,
    }
    return compact_digest(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def cached_operator_decision_judgment(cache_key: str) -> dict[str, Any] | None:
    """Return a cached LLM judgment for an identical message/package batch."""

    cache = operator_decision_state().get("judge_cache")
    if not isinstance(cache, dict):
        return None
    value = cache.get(cache_key)
    return value if isinstance(value, dict) else None


def record_operator_decision_judgment(cache_key: str, judgment: dict[str, Any]) -> None:
    """Persist a bounded cache of LLM operator-decision judgments."""

    state = state_payload()
    section = state.setdefault("operator_decisions", {})
    cache = section.setdefault("judge_cache", {})
    if not isinstance(cache, dict):
        cache = {}
        section["judge_cache"] = cache
    cache[cache_key] = {
        **judgment,
        "cached_at": now_iso(),
        "judge_version": OPERATOR_DECISION_JUDGE_VERSION,
    }
    if len(cache) > 120:
        for key in list(cache.keys())[: len(cache) - 120]:
            del cache[key]
    write_state_payload(state)


def parse_json_object(text: str) -> dict[str, Any] | None:
    """Parse a JSON object from plain text or a fenced JSON response."""

    candidate = text.strip()
    if not candidate:
        return None
    if candidate.startswith("```"):
        candidate = re.sub(r"^```(?:json)?\s*", "", candidate, flags=re.IGNORECASE).strip()
        candidate = re.sub(r"\s*```$", "", candidate).strip()
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            parsed = json.loads(candidate[start : end + 1])
        except json.JSONDecodeError:
            return None
    return parsed if isinstance(parsed, dict) else None


def run_operator_decision_llm_judge(messages: list[dict[str, Any]], packages: list[dict[str, Any]]) -> dict[str, Any]:
    """Ask Codex to classify operator intent from context and current packages."""

    codex_path = shutil.which("codex")
    if not codex_path:
        return {
            "action": "no_decision",
            "confidence": 0,
            "message_digest": "",
            "package_id": "",
            "operator_message_summary_ja": "",
            "reason_ja": "codex CLI が見つからないため、LLM 判定を実行できませんでした。",
        }

    prompt_payload = {
        "approval_packages": [approval_package_judge_card(package) for package in packages[:24]],
        "decision_policy": {
            "approve_package": "Use only when the operator clearly authorizes exactly one current package, either directly or from the local conversation context.",
            "ask_clarification": "Use when the operator seems willing to proceed but the target package is ambiguous.",
            "hold": "Use when the operator asks to stop, postpone, reject, or not edit.",
            "no_decision": "Use for questions, status requests, discussion, or messages that do not authorize a package.",
        },
        "messages_newest_first": [operator_message_judge_card(message) for message in messages],
        "safety_rules": [
            "Never infer approval from silence.",
            "Do not approve more than one package.",
            "Do not invent package ids.",
            "If the package target is not exactly one of approval_packages, return ask_clarification or no_decision.",
            "The code will enforce workorder safety; your job is only semantic intent and target selection.",
        ],
    }
    prompt = (
        "You are the semantic operator-decision judge for the route2048 automation control plane.\n"
        "Inspect messages_newest_first and choose the newest message that clearly approves exactly one approval package.\n"
        "Ignore newer messages that are implementation requests, status questions, complaints, pasted logs, or other meta discussion "
        "when they do not approve a current package. Return no_decision only when no message in the batch approves a package.\n"
        "Return only JSON matching the provided schema. Do not write prose outside JSON.\n\n"
        f"{json.dumps(prompt_payload, ensure_ascii=False, indent=2)}\n"
    )
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".schema.json", delete=False) as schema_file:
        json.dump(OPERATOR_DECISION_JUDGE_SCHEMA, schema_file, ensure_ascii=False)
        schema_path = schema_file.name
    output_path = ""
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as output_file:
            output_path = output_file.name
        completed = subprocess.run(
            [
                codex_path,
                "exec",
                "-C",
                str(AUTOMATION_ROOT),
                "-s",
                "read-only",
                "--ephemeral",
                "--color",
                "never",
                "--output-schema",
                schema_path,
                "--output-last-message",
                output_path,
                "-",
            ],
            cwd=WORKSPACE_ROOT,
            input=prompt,
            text=True,
            capture_output=True,
            timeout=OPERATOR_DECISION_JUDGE_TIMEOUT_SECONDS,
            check=False,
        )
        output_text = ""
        if output_path:
            try:
                output_text = Path(output_path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                output_text = ""
        parsed = parse_json_object(output_text) or parse_json_object(completed.stdout) or parse_json_object(completed.stderr)
        if completed.returncode != 0 or not parsed:
            tail = (completed.stdout + completed.stderr)[-800:]
            return {
                "action": "no_decision",
                "confidence": 0,
                "message_digest": "",
                "package_id": "",
                "operator_message_summary_ja": "",
                "reason_ja": f"LLM 判定が JSON を返せませんでした: {tail}",
            }
        return parsed
    except subprocess.TimeoutExpired:
        return {
            "action": "no_decision",
            "confidence": 0,
            "message_digest": "",
            "package_id": "",
            "operator_message_summary_ja": "",
            "reason_ja": "LLM 判定がタイムアウトしました。",
        }
    finally:
        Path(schema_path).unlink(missing_ok=True)
        if output_path:
            Path(output_path).unlink(missing_ok=True)


def judge_operator_approval_messages(
    messages: list[dict[str, Any]],
    packages: list[dict[str, Any]],
    *,
    persist_judgment: bool,
) -> dict[str, Any]:
    """Return the semantic LLM judgment for recent operator messages."""

    cache_key = operator_decision_judge_cache_key(messages, packages)
    cached = cached_operator_decision_judgment(cache_key)
    if cached:
        return cached
    judgment = run_operator_decision_llm_judge(messages, packages)
    if persist_judgment:
        record_operator_decision_judgment(cache_key, judgment)
    return judgment


def next_operator_approval_decision(
    packages: list[dict[str, Any]],
    *,
    persist_judgment: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]] | tuple[None, None]:
    """Return the first unprocessed LLM-classified package approval."""

    processed = set(str(value) for value in operator_decision_state().get("processed_message_digests", []))
    messages = [message for message in reversed(operator_user_messages()) if message["digest"] not in processed]
    messages = messages[:OPERATOR_DECISION_JUDGE_MAX_MESSAGES]
    if not messages or not packages:
        return None, None

    packages_by_id = {str(package["id"]): package for package in packages}
    messages_by_digest = {str(message["digest"]): message for message in messages}
    judgment = judge_operator_approval_messages(messages, packages, persist_judgment=persist_judgment)
    if str(judgment.get("action") or "") != "approve_package":
        return None, None
    try:
        confidence = float(judgment.get("confidence") or 0)
    except (TypeError, ValueError):
        return None, None
    if confidence < OPERATOR_DECISION_CONFIDENCE_MIN:
        return None, None
    package = packages_by_id.get(str(judgment.get("package_id") or ""))
    message = messages_by_digest.get(str(judgment.get("message_digest") or ""))
    if not package or not message:
        return None, None
    return (
        {
            "approved_at": now_iso(),
            "confidence": confidence,
            "judge_reason_ja": str(judgment.get("reason_ja") or "")[:1200],
            "judge_version": OPERATOR_DECISION_JUDGE_VERSION,
            "message": str(message.get("text") or "")[-2000:],
            "message_digest": message["digest"],
            "operator_message_summary_ja": str(judgment.get("operator_message_summary_ja") or "")[:600],
            "package_id": package["id"],
            "package_key": package["key"],
            "thread_id": message["thread_id"],
            "type": "approve_package",
        },
        package,
    )


def record_operator_decision(decision: dict[str, Any], package: dict[str, Any], workorder_id: str) -> None:
    """Persist an operator decision in state and approvals.json."""

    state = state_payload()
    section = state.setdefault("operator_decisions", {})
    processed = [str(value) for value in section.get("processed_message_digests", []) if value]
    if decision["message_digest"] not in processed:
        processed.append(decision["message_digest"])
    section["processed_message_digests"] = processed[-300:]
    section["last_decision"] = {
        **decision,
        "package_title": package.get("title"),
        "source_dirty_groups": package.get("source_dirty_groups", []),
        "source_dirty_paths": package.get("source_dirty_paths", []),
        "source_proposal_ids": package.get("source_proposal_ids", []),
        "source_queue_ids": package.get("source_queue_ids", []),
        "workorder_id": workorder_id,
    }
    section["last_decision_at"] = decision["approved_at"]
    write_state_payload(state)

    approvals = read_approvals()
    package_approvals = approvals.setdefault("operator_package_approvals", [])
    if not isinstance(package_approvals, list):
        raise SystemExit("approvals.json field `operator_package_approvals` must be a list when present")
    if not any(entry.get("message_digest") == decision["message_digest"] for entry in package_approvals if isinstance(entry, dict)):
        package_approvals.append(
            {
                **decision,
                "package_title": package.get("title"),
                "source_dirty_groups": package.get("source_dirty_groups", []),
                "source_dirty_paths": package.get("source_dirty_paths", []),
                "source_proposal_ids": package.get("source_proposal_ids", []),
                "source_queue_ids": package.get("source_queue_ids", []),
                "workorder_id": workorder_id,
            }
        )
    write_json(APPROVALS_PATH, approvals)


def approval_package_pending_is_shadowed(queue: list[dict[str, Any]], item: dict[str, Any]) -> bool:
    """Return whether an older pending approval package is superseded by active same-scope work."""

    if item.get("kind") != APPROVAL_PACKAGE_WORKORDER_KIND or item.get("status") != "pending":
        return False
    package_key = str(item.get("approval_package_key") or "")
    if not package_key:
        return False
    item_id = str(item.get("id") or "")
    for other in queue:
        if other.get("kind") != APPROVAL_PACKAGE_WORKORDER_KIND:
            continue
        if str(other.get("id") or "") == item_id:
            continue
        if str(other.get("approval_package_key") or "") != package_key:
            continue
        if other.get("status") not in CLOSED_QUEUE_STATUSES and other.get("status") != "pending":
            return True
    return False


def approval_package_workorder_exists(queue: list[dict[str, Any]], package_id: str, package_key: str = "") -> dict[str, Any] | None:
    """Return an existing active approval-package workorder for a package."""

    same_key_active: dict[str, Any] | None = None
    for item in queue:
        if item.get("kind") != APPROVAL_PACKAGE_WORKORDER_KIND or item.get("status") in CLOSED_QUEUE_STATUSES:
            continue
        if item.get("approval_package_id") == package_id:
            return item
        if package_key and item.get("approval_package_key") == package_key and item.get("status") != "pending" and same_key_active is None:
            same_key_active = item
    return same_key_active


def queue_item_from_approval_package(package: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    """Create a worker workorder from an approved operator package."""

    timestamp = now_iso()
    item_id = f"approved-{package['id']}-{decision['message_digest']}"
    item = {
        "approval": decision,
        "approval_package_id": package["id"],
        "approval_package_items": package.get("items", []),
        "approval_package_key": package["key"],
        "approval_package_recommendation": package.get("recommendation", ""),
        "approval_package_title": package["title"],
        "attempts": 0,
        "created_at": timestamp,
        "decision_surface": "control_plane",
        "dispatch_owner_area": package["dispatch_owner_area"],
        "dispatch_worker_lane": package["dispatch_worker_lane"],
        "id": item_id,
        "kind": APPROVAL_PACKAGE_WORKORDER_KIND,
        "owner_area": package["owner_area"],
        "source_dirty_groups": package.get("source_dirty_groups", []),
        "source_dirty_paths": package.get("source_dirty_paths", []),
        "source_proposal_ids": package.get("source_proposal_ids", []),
        "source_queue_ids": package.get("source_queue_ids", []),
        "status": "pending",
        "summary": f"Operator approved package `{package['title']}` from the control-plane thread.",
        "title": f"Approved package: {package['title']}",
        "updated_at": timestamp,
    }
    enrich_item_worker_routing(item)
    item["display_name"] = display_name_for_item(item)
    return item


def apply_operator_approval_to_source_items(queue: list[dict[str, Any]], package: dict[str, Any], decision: dict[str, Any], workorder_id: str) -> bool:
    """Mark source queue items as approved so their waiting worker can be reused."""

    changed = False
    source_queue_ids = set(str(value) for value in package.get("source_queue_ids", []) if value)
    timestamp = now_iso()
    for item in queue:
        if str(item.get("id") or "") not in source_queue_ids:
            continue
        before = json.dumps(item, ensure_ascii=False, sort_keys=True)
        item["approved_at"] = decision["approved_at"]
        item["approved_by"] = "control-plane-thread"
        item["approved_package_id"] = package["id"]
        item["approved_package_workorder_id"] = workorder_id
        item["needs_user"] = False
        item["operator_decision_status"] = "approved"
        item["operator_decision_thread_id"] = decision["thread_id"]
        item["status"] = "approved_by_operator"
        item["updated_at"] = timestamp
        changed = before != json.dumps(item, ensure_ascii=False, sort_keys=True) or changed
    return changed


def dispatch_operator_approval_package(args: argparse.Namespace, decision: dict[str, Any], package: dict[str, Any]) -> dict[str, Any]:
    """Queue and dispatch a worker turn for an approved package."""

    queue = read_queue()
    existing = approval_package_workorder_exists(queue, str(package["id"]), str(package.get("key") or ""))
    if existing:
        if existing.get("status") == "pending":
            return dispatch_queue_item(
                existing,
                args,
                action="operator_approval_dispatch",
                notes=["Dispatched an existing operator-approved package workorder."],
            )
        return {
            "ok": True,
            "mutated": False,
            "action": "operator_approval_waiting",
            "selected_item": existing,
            "operator_decision": decision,
            "reason": f"approval package workorder is already {existing.get('status')}",
        }

    item = queue_item_from_approval_package(package, decision)
    if args.dry_run:
        return {
            "ok": True,
            "mutated": False,
            "action": "operator_approval_dispatch",
            "operator_decision": decision,
            "selected_item": item,
            "workorder_path": workspace_relative(workorder_path_for(item)),
            "worker_prompt_sha256_16": compact_digest(worker_prompt_for_workorder(item, workorder_path_for(item))),
        }

    queue.append(item)
    source_changed = apply_operator_approval_to_source_items(queue, package, decision, item["id"])
    workers = load_workers()
    workers_changed = reconcile_worker_waiting_state(queue, workers)
    write_queue(queue)
    if source_changed or workers_changed:
        write_json(WORKERS_PATH, workers)
    record_operator_decision(decision, package, item["id"])
    return dispatch_queue_item(
        item,
        args,
        action="operator_approval_dispatch",
        notes=["Queued and dispatched an operator-approved package from the control-plane thread."],
    )


def multi_action_is_idle_digest(action: str, item: dict[str, Any] | None) -> bool:
    """Return whether a multi-action notification is only a status/digest reminder."""

    if action != "multi_action" or not item:
        return False
    actions = item.get("actions") or []
    return bool(actions) and all(str(result.get("action") or "") in {"approval_needed", "no_op"} for result in actions)


def build_control_plane_digest() -> dict[str, Any]:
    """Build a human-oriented digest of current route2048 automation state."""

    queue = read_queue()
    workers = load_workers()
    edit_excluded_routing_keys = edit_unavailable_worker_routing_keys(workers)
    fix_excluded_routing_keys = fix_unavailable_worker_routing_keys(workers)
    read_excluded_routing_keys = read_unavailable_worker_routing_keys(workers)
    proposals = build_legacy_import_proposals(read_legacy_findings())
    queued_ids = {str(item.get("id")) for item in queue}
    pending_result_paths = unsynced_result_paths(queue)
    thread_cache: dict[str, dict[str, Any] | None] = {}
    raw_waiting_queue_items = [item for item in queue if item.get("status") == "needs_user"]
    stale_decision_items = [
        item for item in raw_waiting_queue_items if queue_item_is_stale_decision(item, thread_cache=thread_cache)
    ]
    waiting_queue_items = [
        item for item in raw_waiting_queue_items if not queue_item_is_stale_decision(item, thread_cache=thread_cache)
    ]
    close_candidates = [item for item in queue if item.get("status") == "close_candidate"]
    active_discoveries = [item for item in queue if item.get("kind") == "discovery_scan" and item.get("status") in {"pending", "dispatched", "result_requested"}]
    discovery_results = [item for item in queue if item.get("kind") == "discovery_scan" and item.get("status") not in {"pending", "dispatched", "result_requested"}]
    routed_waiting_queue_items = [enrich_item_worker_routing(dict(item)) for item in waiting_queue_items]
    routed_stale_decision_items = [enrich_item_worker_routing(dict(item)) for item in stale_decision_items]
    routed_close_candidates = [enrich_item_worker_routing(dict(item)) for item in close_candidates]
    routed_active_discoveries = [enrich_item_worker_routing(dict(item)) for item in active_discoveries]
    approval_proposals = [proposal for proposal in proposals if proposal.get("bucket") == "approval_needed"]
    unqueued_approval_proposals = [proposal for proposal in approval_proposals if not proposal_has_queue_item(queue, proposal)]
    product_auto_status = product_worktree_auto_commit_status()
    product_dirty_candidates = product_worktree_dirty_approval_candidates(product_auto_status)
    canonical_auto_status = auto_commit_status()
    approval_packages = build_approval_packages(queue, unqueued_approval_proposals, product_dirty_candidates)
    decision_workorders = [item for item in queue if item.get("kind") == DECISION_WORKORDER_KIND]
    dispatchable_proposals = [
        proposal
        for proposal in proposals
        if proposal.get("bucket") in DISPATCHABLE_BUCKETS and proposal.get("id") not in queued_ids
    ]
    unblocked_dispatchable = [
        proposal
        for proposal in dispatchable_proposals
        if item_routing_key(enrich_item_worker_routing(dict(proposal))) not in read_excluded_routing_keys
    ]
    fix_candidates = reviewed_fix_candidates(queue, fix_excluded_routing_keys)
    next_discovery = next_discovery_candidate(queue, read_excluded_routing_keys)
    product_status = product_worktree_status()
    product_summary = product_worktree_digest_summary(product_status, product_auto_status)
    release_summary = release_digest_summary(release_status("staging"), queue)
    worker_truth = worker_runtime_truth_summary(workers)
    discovery_finding_count = len(
        [
            item
            for item in routed_waiting_queue_items
            if item.get("kind") == "discovery_scan" and item.get("result_status") == "discovery_findings"
        ]
    )
    digest = {
        "counts": {
            "queue_items": len(queue),
            "unsynced_worker_results": len(pending_result_paths),
            "waiting_queue_items": len(waiting_queue_items),
            "raw_waiting_queue_items": len(raw_waiting_queue_items),
            "stale_decision_items": len(stale_decision_items),
            "new_discovery_findings": discovery_finding_count,
            "close_candidates": len(close_candidates),
            "safe_fix_candidates_unblocked": len(fix_candidates),
            "approval_needed_legacy": len(unqueued_approval_proposals),
            "approval_needed_legacy_total": len(approval_proposals),
            "approval_packages": len(approval_packages),
            "product_dirty_approval_groups": len(product_dirty_candidates),
            "decision_workorders": len(decision_workorders),
            "dispatchable_legacy_unqueued": len(dispatchable_proposals),
            "dispatchable_legacy_unblocked": len(unblocked_dispatchable),
            "active_discoveries": len(active_discoveries),
            "completed_discoveries": len(discovery_results),
            "waiting_workers": worker_truth["waiting_workers"],
            "running_workers": worker_truth["running_worker_processes"],
            "running_workers_without_session": worker_truth["running_workers_without_session"],
            "stale_running_workers": worker_truth["stale_running_workers"],
            "reusable_worker_threads": worker_truth["reusable_worker_threads"],
            "needs_attention_workers": worker_truth["needs_attention_workers"],
            "result_only_workers": worker_truth["result_only_workers"],
            "canonical_auto_commit_candidates": len(canonical_auto_status.get("dirty_files") or [])
            if canonical_auto_status.get("committable")
            else 0,
            "product_worktree_auto_commit_candidates": len(product_auto_status.get("dirty_files") or [])
            if product_auto_status.get("committable")
            else 0,
            "staging_release_candidate": 1 if release_summary.get("candidate") else 0,
            "staging_release_deployable": 1 if release_summary.get("deployable") else 0,
            "staging_release_pending": 1 if release_summary.get("pending_queue_item") else 0,
        },
        "unsynced_worker_results": [workspace_relative(path) for path in pending_result_paths],
        "excluded_routing_keys": sorted(edit_excluded_routing_keys),
        "excluded_owner_areas": sorted(edit_excluded_routing_keys),
        "edit_excluded_routing_keys": sorted(edit_excluded_routing_keys),
        "fix_excluded_routing_keys": sorted(fix_excluded_routing_keys),
        "read_excluded_routing_keys": sorted(read_excluded_routing_keys),
        "waiting_queue_items": [
            {
                "id": item.get("id"),
                "owner_area": item.get("dispatch_owner_area") or item.get("owner_area"),
                "worker_lane": item.get("dispatch_worker_lane"),
                "conflict_key": item.get("conflict_key"),
                "display_name": item.get("display_name") or display_name_for_item(item),
                "decision_surface": item.get("decision_surface", "worker_thread"),
                "kind": item.get("kind"),
                "needs_user": item.get("needs_user", False),
                "next_action": item.get("next_action"),
                "recommendation": item.get("recommendation"),
                "result_path": item.get("result_path"),
                "risk": item.get("risk"),
                "session_id": item.get("session_id", ""),
                "status": item.get("result_status") or item.get("status"),
                "queue_status": item.get("status"),
                "source_path": item.get("source_path"),
                "title": item.get("title") or item.get("display_name") or item.get("id"),
                "worker_thread_archived": item.get("worker_thread_archived", False),
                "worker_thread_archived_at": item.get("worker_thread_archived_at", ""),
                "workorder_path": item.get("workorder_path"),
                "message": worker_result_user_message(item),
                "summary": queue_issue_summary(item),
            }
            for item in routed_waiting_queue_items
        ],
        "stale_decision_items": [
            {
                "id": item.get("id"),
                "owner_area": item.get("dispatch_owner_area") or item.get("owner_area"),
                "worker_lane": item.get("dispatch_worker_lane"),
                "display_name": item.get("display_name") or display_name_for_item(item),
                "decision_surface": "control_plane",
                "kind": item.get("kind"),
                "needs_user": False,
                "next_action": "requeue_investigation"
                if item.get("kind") in STALE_DECISION_REVALIDATION_KINDS
                else "close_candidate",
                "recommendation": "more_investigation"
                if item.get("kind") in STALE_DECISION_REVALIDATION_KINDS
                else "close_candidate",
                "result_path": item.get("result_path"),
                "risk": item.get("risk"),
                "session_id": item.get("session_id", ""),
                "status": item.get("result_status") or item.get("status"),
                "queue_status": item.get("status"),
                "title": item.get("title") or item.get("display_name") or item.get("id"),
                "worker_thread_archived": True,
                "worker_thread_archived_at": item.get("worker_thread_archived_at", ""),
                "workorder_path": item.get("workorder_path"),
                "message": worker_result_user_message(item),
                "summary": queue_issue_summary(item),
            }
            for item in routed_stale_decision_items
        ],
        "approval_needed_proposals": [
            {
                "id": proposal.get("id"),
                "owner_area": enrich_item_worker_routing(dict(proposal)).get("dispatch_owner_area"),
                "worker_lane": enrich_item_worker_routing(dict(proposal)).get("dispatch_worker_lane"),
                "title": proposal.get("title"),
                "priority": proposal.get("priority"),
                "severity": proposal.get("severity"),
                "summary": proposal_issue_summary(proposal),
            }
            for proposal in unqueued_approval_proposals
        ],
        "approval_packages": approval_packages,
        "product_dirty_approval_candidates": product_dirty_candidates,
        "dispatchable_legacy_unqueued": [
            {
                "id": proposal.get("id"),
                "owner_area": enrich_item_worker_routing(dict(proposal)).get("dispatch_owner_area"),
                "worker_lane": enrich_item_worker_routing(dict(proposal)).get("dispatch_worker_lane"),
                "owner_blocked": item_routing_key(enrich_item_worker_routing(dict(proposal))) in read_excluded_routing_keys,
                "edit_blocked": item_routing_key(enrich_item_worker_routing(dict(proposal))) in edit_excluded_routing_keys,
                "read_blocked": item_routing_key(enrich_item_worker_routing(dict(proposal))) in read_excluded_routing_keys,
                "title": proposal.get("title"),
                "bucket": proposal.get("bucket"),
                "summary": proposal_issue_summary(proposal),
            }
            for proposal in dispatchable_proposals
        ],
        "safe_fix_candidates": [
            {
                "id": item.get("id"),
                "owner_area": item.get("dispatch_owner_area") or item.get("owner_area"),
                "worker_lane": item.get("dispatch_worker_lane"),
                "display_name": item.get("display_name") or display_name_for_item(item),
                "kind": item.get("kind"),
                "needs_user": item.get("needs_user", False),
                "next_action": item.get("next_action"),
                "recommendation": item.get("recommendation"),
                "risk": item.get("risk"),
                "session_id": item.get("session_id", ""),
                "status": item.get("result_status") or item.get("status"),
                "title": item.get("title") or item.get("display_name") or item.get("id"),
                "summary": queue_issue_summary(item),
            }
            for item in fix_candidates
        ],
        "canonical_checkout": auto_commit_digest_summary(canonical_auto_status),
        "product_worktree_auto_commit": auto_commit_digest_summary(product_auto_status),
        "product_worktree": product_summary,
        "release": release_summary,
        "close_candidates": [
            {
                "id": item.get("id"),
                "owner_area": item.get("dispatch_owner_area") or item.get("owner_area"),
                "worker_lane": item.get("dispatch_worker_lane"),
                "title": item.get("title") or item.get("display_name") or item.get("id"),
                "summary": queue_issue_summary(item),
            }
            for item in routed_close_candidates
        ],
        "active_discoveries": [
            {
                "id": item.get("id"),
                "owner_area": item.get("dispatch_owner_area"),
                "worker_lane": item.get("dispatch_worker_lane"),
                "title": item.get("title"),
                "status": item.get("status"),
            }
            for item in routed_active_discoveries
        ],
        "next_discovery": (
            {
                "id": next_discovery.get("id"),
                "owner_area": next_discovery.get("dispatch_owner_area"),
                "worker_lane": next_discovery.get("dispatch_worker_lane"),
                "conflict_key": next_discovery.get("conflict_key"),
                "title": next_discovery.get("title"),
                "focus": next_discovery.get("focus", []),
            }
            if next_discovery
            else None
        ),
    }
    digest["operator_inbox"] = build_operator_inbox(digest)
    return digest


def auto_commit_digest_summary(status: dict[str, Any]) -> dict[str, Any]:
    """Return compact auto-commit state for next-step reporting."""

    dirty_files = list(status.get("dirty_files") or [])
    blocked_entries = list(status.get("blocked_entries") or [])
    execution_gated_entries = list(status.get("execution_gated_entries") or [])
    blocked_groups = sorted(
        {
            str(entry.get("group"))
            for entry in blocked_entries
            if isinstance(entry, dict) and entry.get("group")
        }
    )
    return {
        "blocked": bool(status.get("blocked")),
        "blocked_count": len(blocked_entries),
        "blocked_groups": blocked_groups,
        "committable": bool(status.get("committable")),
        "dirty_count": len(dirty_files),
        "dirty_examples": dirty_files[:8],
        "execution_gated_count": len(execution_gated_entries),
        "execution_gated_examples": [
            {
                "path": entry.get("path"),
                "reason": entry.get("execution_gate_reason"),
            }
            for entry in execution_gated_entries[:8]
            if isinstance(entry, dict)
        ],
    }


def product_worktree_digest_summary(status: dict[str, Any], auto_status: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a compact operator-facing product worktree status."""

    action = product_sync_action(status) or "none"
    auto_status = auto_status or {}
    blockers = [str(blocker) for blocker in status.get("control_blockers") or status.get("blockers") or [] if blocker]
    product_dirty_files = list(status.get("product_dirty_files") or [])
    canonical_dirty_files = list(status.get("canonical_dirty_files") or [])
    integration_paths = list(status.get("integration_paths") or [])
    dirty_groups = sorted({str(entry.get("group")) for entry in auto_status.get("blocked_entries") or [] if entry.get("group")})
    dirty_group_suffix = f" 要判断グループ: {', '.join(dirty_groups)}。" if dirty_groups else ""
    if action == "product_worktree_sync_blocked":
        reason = blockers[0] if blockers else "unknown blocker"
        message = (
            "automation product worktree の同期が止まっています。"
            f"主な理由: {reason}。"
            f"worktree dirty {len(product_dirty_files)}件、canonical dirty {len(canonical_dirty_files)}件。"
            f"{dirty_group_suffix}"
            "この状態では worktree の最新化、統合、staging deploy 判定が先に進みにくくなります。"
        )
    elif action == "product_worktree_merge_resolution":
        message = (
            "automation product worktree の変更を develop に統合する前に conflict 確認が必要です。"
            f"統合対象 {len(integration_paths)}件、worktree dirty {len(product_dirty_files)}件。"
        )
    elif action == "product_worktree_integrate":
        message = (
            "automation product worktree の commit を develop に統合できる候補があります。"
            f"統合対象 {len(integration_paths)}件。"
        )
    elif action == "product_worktree_sync":
        message = (
            "automation product worktree を canonical develop に追従させる同期候補があります。"
            f"develop との差分 source_ahead={status.get('source_ahead', 0)}。"
        )
    else:
        message = "automation product worktree は、この digest 上では次の同期ブロッカーになっていません。"
    return {
        "action": action,
        "blocked": bool(status.get("blocked")),
        "needs_attention": bool(status.get("needs_attention")),
        "message": message,
        "source_branch": status.get("source_branch", ""),
        "product_branch": status.get("product_branch", ""),
        "canonical_head": status.get("canonical_head", ""),
        "product_head": status.get("product_head", ""),
        "source_ahead": int(status.get("source_ahead") or 0),
        "product_ahead": int(status.get("product_ahead") or 0),
        "blockers": blockers[:8],
        "integration_blockers": list(status.get("integration_blockers") or [])[:8],
        "product_dirty_count": len(product_dirty_files),
        "canonical_dirty_count": len(canonical_dirty_files),
        "integration_path_count": len(integration_paths),
        "dirty_approval_group_count": len(dirty_groups),
        "dirty_approval_groups": dirty_groups,
        "product_dirty_examples": product_dirty_files[:8],
        "canonical_dirty_examples": canonical_dirty_files[:8],
        "integration_path_examples": integration_paths[:8],
    }


def release_digest_summary(status: dict[str, Any], queue: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the staging release state used by operator-facing next-step text."""

    release_id = release_id_for_status(status) if status.get("candidate") and status.get("source_head") else ""
    pending_item = pending_release_queue_item(queue)
    existing_item = next((item for item in queue if release_id and item.get("id") == release_id), None)
    pending_payload = None
    if pending_item:
        pending_payload = {
            "id": pending_item.get("id"),
            "title": pending_item.get("title"),
            "source_head": pending_item.get("source_head", ""),
            "status": pending_item.get("status"),
        }
    return {
        "blocked": bool(status.get("blocked")),
        "blockers": [str(blocker) for blocker in status.get("blockers") or [] if blocker][:8],
        "candidate": bool(status.get("candidate")),
        "deployable": bool(status.get("deployable")),
        "env": status.get("env", "staging"),
        "existing_queue_item_status": existing_item.get("status") if existing_item else "",
        "ok": bool(status.get("ok")),
        "pending_queue_item": pending_payload,
        "release_id": release_id,
        "source_ahead": int(status.get("source_ahead") or 0),
        "source_branch": status.get("source_branch", ""),
        "source_head": status.get("source_head", ""),
        "target_ahead": int(status.get("target_ahead") or 0),
        "target_branch": status.get("target_branch", ""),
        "target_head": status.get("target_head", ""),
        "warnings": [str(warning) for warning in status.get("warnings") or [] if warning][:8],
    }


def git_snapshot(cwd: Path, *, label: str) -> dict[str, Any]:
    """Return a compact git worktree snapshot for operator output."""

    try:
        dirty_files = git_status_lines(cwd)
        return {
            "label": label,
            "path": workspace_relative(cwd),
            "branch": git_branch(cwd),
            "head": git_rev("HEAD", cwd=cwd),
            "dirty": bool(dirty_files),
            "dirty_count": len(dirty_files),
            "dirty_examples": dirty_files[:8],
            "ok": True,
        }
    except BaseException as exc:
        return {
            "label": label,
            "path": workspace_relative(cwd),
            "ok": False,
            "error": str(exc),
        }


def build_runtime_snapshot() -> dict[str, Any]:
    """Return the current git/ref truth immediately before operator JSON is emitted."""

    snapshot = {
        "checked_at": now_iso(),
        "canonical": git_snapshot(CANONICAL_PRODUCT_ROOT, label="canonical"),
        "product_worktree": git_snapshot(PRODUCT_ROOT, label="automation_product_worktree"),
        "release": {},
    }
    try:
        source_branch = release_config("staging")["source_branch"]
        target_branch = release_config("staging")["target_branch"]
        source_ahead, target_ahead = git_left_right(source_branch, target_branch, cwd=CANONICAL_PRODUCT_ROOT)
        snapshot["release"] = {
            "env": "staging",
            "source_branch": source_branch,
            "target_branch": target_branch,
            "source_head": git_rev(source_branch, cwd=CANONICAL_PRODUCT_ROOT),
            "target_head": git_rev(target_branch, cwd=CANONICAL_PRODUCT_ROOT),
            "source_ahead": source_ahead,
            "target_ahead": target_ahead,
            "ok": True,
        }
    except BaseException as exc:
        snapshot["release"] = {"env": "staging", "ok": False, "error": str(exc)}
    return snapshot


def operator_category_for_waiting_item(item: dict[str, Any]) -> str:
    """Return the operator-facing category for a waiting queue item."""

    status = str(item.get("status") or "")
    kind = str(item.get("kind") or "")
    if status == "safe_fix_candidate":
        return "修正候補"
    if kind == "discovery_scan" and status == "discovery_findings":
        return "新規発見"
    if status == "staging_deploy_blocked" or str(item.get("id") or "").startswith("release-staging-"):
        return "デプロイ保留"
    if status in {"approval_required", "still_valid", "fix_blocked", "merge_blocked"}:
        return "判断待ち"
    return "確認待ち"


def suggested_operator_reply(item: dict[str, Any], *, autonomous: bool = False) -> str:
    """Return a concise Codex App reply hint for a digest card."""

    if autonomous:
        return "返信不要です。次回以降の heartbeat が自動で次の処理へ進めます。"
    if item.get("worker_thread_archived") or item.get("decision_surface") == "control_plane":
        return "worker スレッドは閉じられています。この control-plane スレッドで自然文の質問や判断を返してください。"
    status = str(item.get("status") or "")
    if status == "safe_fix_candidate":
        return "該当 worker スレッドで「この修正を続けて」と返信すると、その範囲で修正を進めます。"
    if status in {"approval_required", "still_valid", "discovery_findings"}:
        return "該当 worker スレッドで質問するか、「この方針で修正して」と自然文で返信してください。"
    if status == "staging_deploy_blocked":
        return "release worker スレッドで blocker の再確認または再実行を依頼してください。"
    return "必要なら該当 worker スレッドで自然文の質問や追加指示を出してください。"


def operator_card_from_item(item: dict[str, Any], *, category: str, autonomous: bool = False) -> dict[str, Any]:
    """Return one compact Codex App operator card."""

    title = str(item.get("title") or item.get("display_name") or item.get("id") or "untitled")
    area = str(item.get("worker_lane") or item.get("owner_area") or "unknown")
    message = str(item.get("message") or item.get("summary") or "").strip()
    return {
        "area": area,
        "category": category,
        "decision_surface": item.get("decision_surface", "worker_thread"),
        "display_name": item.get("display_name", ""),
        "id": item.get("id"),
        "message": short_human_text(message, limit=300),
        "session_id": item.get("session_id", ""),
        "status": item.get("status") or item.get("queue_status") or "",
        "suggested_reply": suggested_operator_reply(item, autonomous=autonomous),
        "title": title,
        "worker_thread_archived": item.get("worker_thread_archived", False),
    }


def operator_card_from_package(package: dict[str, Any]) -> dict[str, Any]:
    """Return one compact operator card for an approval package."""

    items = package.get("items") if isinstance(package.get("items"), list) else []
    sample = "; ".join(str(item.get("title") or item.get("id") or "") for item in items[:3] if isinstance(item, dict))
    omitted = int(package.get("items_omitted") or 0)
    if omitted:
        sample = f"{sample}; 他 {omitted}件" if sample else f"他 {omitted}件"
    message = f"{package.get('item_count', 0)}件をまとめています。{package.get('recommendation', '')}"
    dirty_paths = package.get("source_dirty_paths") if isinstance(package.get("source_dirty_paths"), list) else []
    if dirty_paths:
        message = f"{message} product worktree 未コミット {len(dirty_paths)}件を含みます。"
    if sample:
        message = f"{message} 主な中身: {sample}"
    return {
        "area": package.get("dispatch_worker_lane") or package.get("owner_area") or "unknown",
        "category": "判断パッケージ",
        "decision_surface": "control_plane",
        "display_index": package.get("display_index"),
        "id": package.get("id"),
        "item_count": package.get("item_count"),
        "message": short_human_text(message, limit=360),
        "package_key": package.get("key"),
        "source_proposal_ids": package.get("source_proposal_ids", []),
        "source_queue_ids": package.get("source_queue_ids", []),
        "source_dirty_groups": package.get("source_dirty_groups", []),
        "source_dirty_paths": dirty_paths,
        "status": "needs_user",
        "suggested_reply": f"{package.get('title')} を進めて、のようにこの control-plane スレッドへ自然文で返してください。",
        "title": package.get("title"),
        "worker_thread_archived": False,
    }


def next_autonomous_step_from_digest(digest: dict[str, Any]) -> str:
    """Return the next likely autonomous action in plain Japanese."""

    counts = digest.get("counts") or {}
    canonical_checkout = digest.get("canonical_checkout") or {}
    product_auto = digest.get("product_worktree_auto_commit") or {}
    product_worktree = digest.get("product_worktree") or {}
    product_action = str(product_worktree.get("action") or "")
    release = digest.get("release") or {}
    if int(counts.get("unsynced_worker_results", 0)):
        return "完了済み worker result を queue に取り込み、修正候補か判断待ちかを仕分けます。"
    if int(counts.get("stale_decision_items", 0)):
        return "古い worker thread に残った判断待ちを、人間の判断箱から外して再検証または整理します。"
    if canonical_checkout.get("committable"):
        return (
            "canonical checkout に commit 可能な未コミット変更があるため、"
            f"まず {canonical_checkout.get('dirty_count', 0)} 件を auto-commit します。"
        )
    if product_auto.get("committable"):
        return (
            "automation product worktree に commit 可能な未コミット変更があるため、"
            f"まず {product_auto.get('dirty_count', 0)} 件を auto-commit します。"
        )
    if product_action == "product_worktree_sync_blocked":
        return "automation product worktree の未コミット変更が同期を止めているため、まずそこを整理する必要があります。"
    if product_action == "product_worktree_merge_resolution":
        return "automation product worktree の統合 conflict を専用 worker に確認させます。"
    if product_action == "product_worktree_integrate":
        return "automation product worktree の commit を develop へ統合します。"
    if product_action == "product_worktree_sync":
        return "automation product worktree を canonical develop の最新状態に同期します。"
    if release.get("pending_queue_item"):
        pending = release["pending_queue_item"]
        return f"既に queue にある staging release 候補 {pending.get('id')} を release worker に渡します。"
    if release.get("candidate") and release.get("blocked"):
        blockers = release.get("blockers") or []
        detail = f"主な blocker: {blockers[0]}。" if blockers else ""
        return f"staging deploy 候補はありますが release gate で停止しています。{detail}"
    if release.get("deployable"):
        source_ahead = int(release.get("source_ahead") or 0)
        return f"develop が staging より {source_ahead} commit 進んでいるため、次に staging release worker へ渡します。"
    if int(counts.get("safe_fix_candidates_unblocked", 0)):
        return "安全に扱える修正候補を fix worker に渡します。"
    next_discovery = digest.get("next_discovery")
    if next_discovery:
        return f"{next_discovery.get('title')} を read-only worker に渡して新規探索を続けます。"
    if int(counts.get("close_candidates", 0)):
        return "閉じられそうな項目は残っていますが、今すぐ自動 archive できる worker がなければ通常の探索・修正・release を優先します。"
    if int(counts.get("waiting_queue_items", 0)):
        return "判断待ちは保留しつつ、別 lane に安全な作業が出るまで状態を監視します。"
    return "現時点では新しく自動実行できる作業はありません。次回 heartbeat で再確認します。"


def product_worktree_operator_card(summary: dict[str, Any]) -> dict[str, Any] | None:
    """Return a compact operator card when product worktree state blocks progress."""

    action = str(summary.get("action") or "")
    if action not in {
        "product_worktree_sync_blocked",
        "product_worktree_merge_resolution",
        "product_worktree_integrate",
        "product_worktree_sync",
    }:
        return None
    category = "進行ブロッカー" if action == "product_worktree_sync_blocked" else "自動同期候補"
    if action == "product_worktree_sync_blocked":
        suggested = "下の判断 package から該当 change-set を選んで進めると、専用 worker が commit 可能部分と保留部分に分けます。"
    else:
        suggested = "返信不要です。次回以降の heartbeat が自動で次の処理へ進めます。"
    return {
        "area": "control-plane",
        "category": category,
        "decision_surface": "control_plane",
        "id": f"product-worktree-{action}",
        "message": short_human_text(str(summary.get("message") or ""), limit=360),
        "status": "blocked" if action == "product_worktree_sync_blocked" else "pending",
        "suggested_reply": suggested,
        "title": "Automation product worktree",
        "worker_thread_archived": False,
    }


def build_operator_inbox(digest: dict[str, Any]) -> dict[str, Any]:
    """Build the compact operator inbox shown in Codex App JSON output."""

    waiting_items = list(digest.get("waiting_queue_items") or [])
    stale_items = list(digest.get("stale_decision_items") or [])
    safe_items = list(digest.get("safe_fix_candidates") or [])
    approval_packages = list(digest.get("approval_packages") or [])
    new_findings = [
        item
        for item in waiting_items
        if item.get("kind") == "discovery_scan" and item.get("status") == "discovery_findings"
    ]
    attention_items = [
        item
        for item in waiting_items
        if item not in new_findings
    ]
    product_card = product_worktree_operator_card(digest.get("product_worktree") or {})
    system_blockers = [product_card] if product_card and product_card.get("category") == "進行ブロッカー" else []
    system_actions = [product_card] if product_card and product_card.get("category") != "進行ブロッカー" else []
    system_actions.extend(
        operator_card_from_item(item, category="自動再検証候補", autonomous=True)
        for item in stale_items[:6]
    )
    return {
        "next_autonomous_step": next_autonomous_step_from_digest(digest),
        "system_blockers": system_blockers,
        "system_actions": system_actions,
        "new_findings": [
            operator_card_from_item(item, category="新規発見")
            for item in new_findings[:6]
        ],
        "safe_fix_candidates": [
            operator_card_from_item(item, category="自動修正候補", autonomous=True)
            for item in safe_items[:6]
        ],
        "approval_packages": [
            operator_card_from_package(package)
            for package in approval_packages[:8]
        ],
        "operator_attention": [
            operator_card_from_package(package)
            for package in approval_packages[:8]
        ],
        "raw_operator_attention_omitted": max(0, len(attention_items) - 8),
        "close_candidates": [
            operator_card_from_item(item, category="閉じる候補", autonomous=True)
            for item in (digest.get("close_candidates") or [])[:6]
        ],
    }


def digest_fingerprint_payload(digest: dict[str, Any]) -> list[str]:
    """Return stable digest fields for notification dedupe."""

    counts = digest.get("counts") or {}
    product_worktree = digest.get("product_worktree") or {}
    waiting_ids = [str(item.get("id") or "") for item in digest.get("waiting_queue_items", [])]
    stale_ids = [str(item.get("id") or "") for item in digest.get("stale_decision_items", [])]
    approval_ids = [str(item.get("id") or "") for item in digest.get("approval_needed_proposals", [])[:12]]
    package_ids = [str(item.get("id") or "") for item in digest.get("approval_packages", [])[:12]]
    next_discovery = digest.get("next_discovery") or {}
    return [
        str(counts.get("waiting_queue_items", 0)),
        str(counts.get("stale_decision_items", 0)),
        str(counts.get("unsynced_worker_results", 0)),
        str(counts.get("safe_fix_candidates_unblocked", 0)),
        str(counts.get("approval_needed_legacy", 0)),
        str(counts.get("approval_packages", 0)),
        str(counts.get("product_dirty_approval_groups", 0)),
        str(counts.get("dispatchable_legacy_unqueued", 0)),
        str(counts.get("active_discoveries", 0)),
        str(product_worktree.get("action", "")),
        str(product_worktree.get("product_dirty_count", "")),
        str(product_worktree.get("source_ahead", "")),
        str(product_worktree.get("product_ahead", "")),
        str(next_discovery.get("id", "")),
        *waiting_ids,
        *stale_ids,
        *approval_ids,
        *package_ids,
    ]


def format_digest_markdown(digest: dict[str, Any], *, item_limit: int = 6) -> list[str]:
    """Format the control-plane digest as markdown report lines."""

    counts = digest.get("counts") or {}
    inbox = digest.get("operator_inbox") or build_operator_inbox(digest)
    lines = [
        "## Codex App 状況まとめ",
        "",
        (
            f"- 未同期worker結果: {counts.get('unsynced_worker_results', 0)}件"
            f" / 新規発見: {counts.get('new_discovery_findings', 0)}件"
            f" / 自動修正候補: {counts.get('safe_fix_candidates_unblocked', 0)}件"
            f" / 実行中runner: {counts.get('running_workers', 0)}件"
            f" / thread未確認runner: {counts.get('running_workers_without_session', 0)}件"
            f" / 結果のみ完了runner: {counts.get('result_only_workers', 0)}件"
        ),
        (
            f"- read-only探索ブロックlane: {len(digest.get('read_excluded_routing_keys') or [])}件"
            f" / editブロックlane: {len(digest.get('edit_excluded_routing_keys') or [])}件"
        ),
        (
            f"- worker確認済みの判断待ち: {counts.get('waiting_queue_items', 0)}件"
            f" / legacy承認待ち: {counts.get('approval_needed_legacy', 0)}件"
            f" / 判断package: {counts.get('approval_packages', 0)}件"
            f" / 再検証が必要な古い判断待ち: {counts.get('stale_decision_items', 0)}件"
            f" / product dirty要判断group: {counts.get('product_dirty_approval_groups', 0)}件"
            f" / 判断用worker化済み: {counts.get('decision_workorders', 0)}件"
            f" / 未投入の再検証候補: {counts.get('dispatchable_legacy_unqueued', 0)}件"
        ),
        f"- 新規探索の次候補: {(digest.get('next_discovery') or {}).get('title') or 'なし'}",
        f"- 次に自動で進むこと: {inbox.get('next_autonomous_step')}",
        "",
    ]
    system_cards = list(inbox.get("system_blockers") or []) + list(inbox.get("system_actions") or [])
    if system_cards:
        lines.extend(["### いま詰まっていること / 同期状態", ""])
        for item in system_cards[:item_limit]:
            lines.append(f"- {item['title']}: {item['message']}")
        lines.append("")
    lines.extend(["### 判断パッケージ", ""])
    approval_packages = digest.get("approval_packages", [])
    if approval_packages:
        for package in approval_packages[:item_limit]:
            lines.append(f"- {package.get('display_index')}. {package['title']}: {package.get('item_count', 0)}件 / {package.get('recommendation', '')}")
        if len(approval_packages) > item_limit:
            lines.append(f"- ...他 {len(approval_packages) - item_limit} package")
    else:
        lines.append("- なし")
    fix_items = digest.get("safe_fix_candidates", [])
    lines.extend(["", "### 自動修正に回せる候補", ""])
    if fix_items:
        for item in fix_items[:item_limit]:
            lines.append(f"- {item['summary']}")
        if len(fix_items) > item_limit:
            lines.append(f"- ...他 {len(fix_items) - item_limit} 件")
    else:
        lines.append("- なし")
    lines.extend(["", "### まだ調査前または承認なしでは触れない候補", ""])
    approval_items = digest.get("approval_needed_proposals", [])
    if approval_items:
        for item in approval_items[:item_limit]:
            lines.append(f"- {item['summary']}")
        if len(approval_items) > item_limit:
            lines.append(f"- ...他 {len(approval_items) - item_limit} 件")
    else:
        lines.append("- なし")
    lines.extend(["", "### 新規探索", ""])
    next_discovery = digest.get("next_discovery")
    if next_discovery:
        lines.append(f"- 次に起動できる探索: {next_discovery['title']} ({next_discovery['owner_area']})")
    else:
        excluded = ", ".join(digest.get("excluded_owner_areas") or []) or "-"
        lines.append(f"- 今日起動できる探索候補はありません。除外中 owner: {excluded}")
    active = digest.get("active_discoveries", [])
    if active:
        for item in active[:item_limit]:
            lines.append(f"- 実行中/未回収: {item.get('title')} ({item.get('owner_area')}, {item.get('status')})")
    close_candidates = digest.get("close_candidates", [])
    lines.extend(["", "### 閉じられそうな候補", ""])
    if close_candidates:
        for item in close_candidates[:item_limit]:
            lines.append(f"- {item['summary']}")
    else:
        lines.append("- なし")
    return lines


def control_plane_digest_text(*, item_limit: int = 5, digest: dict[str, Any] | None = None) -> str:
    """Return a compact Japanese digest for notifications."""

    digest = digest or build_control_plane_digest()
    counts = digest.get("counts") or {}
    inbox = digest.get("operator_inbox") or build_operator_inbox(digest)
    lines = [
        (
            f"現在の見取り図: 未同期worker結果 {counts.get('unsynced_worker_results', 0)}件、"
            f"新規発見 {counts.get('new_discovery_findings', 0)}件、"
            f"自動修正候補 {counts.get('safe_fix_candidates_unblocked', 0)}件、"
            f"worker確認済みの判断待ち {counts.get('waiting_queue_items', 0)}件、"
            f"legacy承認待ち {counts.get('approval_needed_legacy', 0)}件、"
            f"判断package {counts.get('approval_packages', 0)}件、"
            f"再検証が必要な古い判断待ち {counts.get('stale_decision_items', 0)}件、"
            f"product dirty要判断group {counts.get('product_dirty_approval_groups', 0)}件、"
            f"判断用worker化済み {counts.get('decision_workorders', 0)}件、"
            f"未投入の再検証候補 {counts.get('dispatchable_legacy_unqueued', 0)}件、"
            f"thread未確認runner {counts.get('running_workers_without_session', 0)}件、"
            f"再利用可能thread {counts.get('reusable_worker_threads', 0)}件。"
        )
    ]
    lines.append(f"次に自動で進むこと: {inbox.get('next_autonomous_step')}")
    system_cards = list(inbox.get("system_blockers") or []) + list(inbox.get("system_actions") or [])
    if system_cards:
        lines.append("いま詰まっていること:")
        lines.extend(f"- {item['title']}: {item['message']}" for item in system_cards[:item_limit])
    fix_items = inbox.get("safe_fix_candidates", [])
    if fix_items:
        lines.append("自動修正に回せる主な候補:")
        lines.extend(f"- {item['title']}: {item['message']}" for item in fix_items[:item_limit])
    new_findings = inbox.get("new_findings", [])
    if new_findings:
        lines.append("新しく見つかった主な問題:")
        lines.extend(f"- {item['title']}: {item['message']}" for item in new_findings[:item_limit])
    approval_packages = inbox.get("approval_packages", [])
    if approval_packages:
        lines.append("Codex Appで判断しやすい主なpackage:")
        lines.extend(f"- {item.get('display_index')}. {item['title']}: {item['message']}" for item in approval_packages[:item_limit])
    next_discovery = digest.get("next_discovery")
    if next_discovery:
        lines.append(f"次に起動できる新規探索: {next_discovery['title']} ({next_discovery['owner_area']})")
    return "\n".join(lines)


def codex_app_message_for_payload(action: str, payload: dict[str, Any], digest: dict[str, Any]) -> str:
    """Return the human-facing message the heartbeat should post in Codex App."""

    inbox = digest.get("operator_inbox") or build_operator_inbox(digest)
    counts = digest.get("counts") or {}
    operator_message = str(payload.get("operator_message") or "").strip()
    if not operator_message:
        operator_message = action_result_summary(payload) if action else "状態を確認しました。"

    lines = [
        "route2048 自動化の現在地です。",
        "",
        f"今回: {operator_message}",
        "",
        (
            "いまの状態: "
            f"新規発見 {counts.get('new_discovery_findings', 0)}件、"
            f"自動修正候補 {counts.get('safe_fix_candidates_unblocked', 0)}件、"
            f"判断待ち {counts.get('waiting_queue_items', 0)}件、"
            f"判断package {counts.get('approval_packages', 0)}件、"
            f"再検証が必要な古い判断待ち {counts.get('stale_decision_items', 0)}件、"
            f"product dirty要判断group {counts.get('product_dirty_approval_groups', 0)}件、"
            f"実行中 runner {counts.get('running_workers', 0)}件"
            f"（thread未確認 {counts.get('running_workers_without_session', 0)}件、"
            f"結果回収待ち {counts.get('unsynced_worker_results', 0)}件、"
            f"再利用可能thread {counts.get('reusable_worker_threads', 0)}件）。"
        ),
        f"次に自動で進むこと: {inbox.get('next_autonomous_step')}",
    ]

    system_blockers = inbox.get("system_blockers") or []
    system_actions = inbox.get("system_actions") or []
    if system_blockers:
        lines.extend(["", "いま詰まっていること:"])
        for item in system_blockers[:3]:
            lines.append(f"- {item['title']}: {item['message']}")
            lines.append(f"  次の判断: {item['suggested_reply']}")
    elif system_actions:
        lines.extend(["", "次の同期/統合候補:"])
        for item in system_actions[:3]:
            lines.append(f"- {item['title']}: {item['message']}")

    fix_items = inbox.get("safe_fix_candidates") or []
    if fix_items:
        lines.extend(["", "承認なしで自動修正に回す候補:"])
        for item in fix_items[:3]:
            lines.append(f"- {item['title']}: {item['message']}")

    new_findings = inbox.get("new_findings") or []
    if new_findings:
        lines.extend(["", "新しく見つかった問題:"])
        for item in new_findings[:3]:
            session = f" / thread {item['session_id']}" if item.get("session_id") else ""
            lines.append(f"- {item['title']}{session}: {item['message']}")

    approval_packages = inbox.get("approval_packages") or []
    if approval_packages:
        lines.extend(["", "あなたの判断があると進むpackage:"])
        for item in approval_packages[:4]:
            lines.append(f"- {item.get('display_index')}. {item['title']}: {item['message']}")
            lines.append(f"  返信の目安: {item['suggested_reply']}")

    if not fix_items and not new_findings and not approval_packages:
        lines.extend(["", "今すぐ人間が見るべき項目はありません。"])

    current_state = payload.get("current_state") if isinstance(payload.get("current_state"), dict) else {}
    canonical = current_state.get("canonical") if isinstance(current_state.get("canonical"), dict) else {}
    product = current_state.get("product_worktree") if isinstance(current_state.get("product_worktree"), dict) else {}
    release = current_state.get("release") if isinstance(current_state.get("release"), dict) else {}
    if canonical or product or release:
        lines.extend(["", "最後に再確認した実体:"])
        if canonical.get("ok"):
            dirty = "dirty" if canonical.get("dirty") else "clean"
            lines.append(f"- canonical: {canonical.get('branch') or '-'} {str(canonical.get('head') or '')[:8]} / {dirty}")
        if product.get("ok"):
            dirty = "dirty" if product.get("dirty") else "clean"
            lines.append(f"- automation worktree: {product.get('branch') or '-'} {str(product.get('head') or '')[:8]} / {dirty}")
        if release.get("ok"):
            lines.append(
                "- deploy refs: "
                f"{release.get('source_branch')}...{release.get('target_branch')} = "
                f"{release.get('source_ahead', 0)} / {release.get('target_ahead', 0)}"
            )

    gmail_line = gmail_summary_line(payload.get("gmail_summary") if isinstance(payload.get("gmail_summary"), dict) else None)
    if gmail_line:
        lines.extend(["", gmail_line])

    return "\n".join(lines)


def attach_operator_view(payload: dict[str, Any], *, command: str) -> dict[str, Any]:
    """Attach compact Codex App operator view fields to command output."""

    digest = payload.get("digest") if isinstance(payload.get("digest"), dict) else build_control_plane_digest()
    action = str(payload.get("action") or command)
    if action == "multi_action":
        item = {"actions": payload.get("actions") or []}
        dispatch_result = None
    else:
        item = payload.get("selected_item") if isinstance(payload.get("selected_item"), dict) else None
        dispatch_result = (
            {
                "session_id": payload.get("session_id", ""),
                "reused_existing_worker": payload.get("reused_existing_worker", False),
                "runner_status": payload.get("worker_run_status", ""),
                "worker_start_state": payload.get("worker_start_state", ""),
            }
            if payload.get("session_id") or payload.get("reused_existing_worker")
            else None
        )
    if command == "digest":
        operator_message = "現在の control-plane 状態を Codex App 向けに整理しました。"
    else:
        operator_message = control_plane_operator_message(action, item, dispatch_result) or action_result_summary(payload)
    if "gmail_summary" not in payload and isinstance(payload.get("notification"), dict):
        payload["gmail_summary"] = gmail_summary_from_notification(payload["notification"])
    if isinstance(payload.get("gmail_summary"), dict):
        payload["gmail_status_line"] = gmail_summary_line(payload["gmail_summary"])
    payload["current_state"] = build_runtime_snapshot()
    payload["operator_message"] = operator_message
    payload["digest_counts"] = digest.get("counts", {})
    payload["operator_inbox"] = digest.get("operator_inbox") or build_operator_inbox(digest)
    payload["digest_text"] = control_plane_digest_text(digest=digest)
    payload["codex_app_message"] = codex_app_message_for_payload(action, payload, digest)
    if command == "digest":
        payload["digest"] = digest
    return payload


def compact_operator_item(item: dict[str, Any] | None) -> dict[str, Any]:
    """Return a small selected-item summary safe for heartbeat display."""

    if not isinstance(item, dict):
        return {}
    keys = (
        "id",
        "kind",
        "title",
        "display_name",
        "owner_area",
        "dispatch_owner_area",
        "status",
        "session_id",
        "workorder_path",
    )
    return {key: item[key] for key in keys if item.get(key) not in (None, "", [])}


def compact_operator_dispatch(dispatch: dict[str, Any] | None) -> dict[str, Any]:
    """Return dispatch details without nested prompts or notification previews."""

    if not isinstance(dispatch, dict):
        return {}
    keys = (
        "mode",
        "owner_area",
        "worker_lane",
        "conflict_key",
        "display_name",
        "workorder_id",
        "session_id",
        "runner_status",
        "worker_start_state",
        "runner_run_id",
        "extra_writable_roots",
        "allow_staging_release",
        "allow_product_commit",
        "allow_merge_resolution",
    )
    compact = {key: dispatch[key] for key in keys if dispatch.get(key) not in (None, "", [])}
    network_preflight = dispatch.get("network_preflight")
    if isinstance(network_preflight, dict):
        compact["network_preflight"] = {
            key: network_preflight.get(key)
            for key in ("required", "ok", "skipped", "reason")
            if network_preflight.get(key) not in (None, "")
        }
    command = str(dispatch.get("command") or "")
    if command:
        compact["command"] = command
    return compact


def compact_operator_action(result: dict[str, Any]) -> dict[str, Any]:
    """Return one compact action summary for operator JSON."""

    compact: dict[str, Any] = {
        "action": result.get("action", "unknown"),
        "mutated": bool(result.get("mutated")),
        "summary": action_result_summary(result),
    }
    for key in ("report_path", "session_id", "worker_run_status", "worker_start_state", "workorder_path"):
        if result.get(key) not in (None, "", []):
            compact[key] = result[key]
    selected_item = compact_operator_item(result.get("selected_item") if isinstance(result.get("selected_item"), dict) else None)
    if selected_item:
        compact["selected_item"] = selected_item
    dispatch = compact_operator_dispatch(result.get("dispatch") if isinstance(result.get("dispatch"), dict) else None)
    if dispatch:
        compact["dispatch"] = dispatch
    if isinstance(result.get("dispatches"), list):
        compact["dispatches"] = [
            compact_operator_action(dispatch_result)
            for dispatch_result in result["dispatches"]
            if isinstance(dispatch_result, dict)
        ]
    if isinstance(result.get("sync"), dict):
        sync = result["sync"]
        compact["sync"] = {
            "synced_count": len(sync.get("synced") or []),
            "missing_count": len(sync.get("missing") or []),
            "skipped_count": len(sync.get("skipped") or []),
        }
    if isinstance(result.get("auto_commit"), dict):
        auto_commit = result["auto_commit"]
        compact["auto_commit"] = {
            "commit_count": len(auto_commit.get("commits") or []),
            "blocked_count": len(auto_commit.get("blocked_entries") or []),
            "skipped_count": len(auto_commit.get("skipped_groups") or []),
        }
    if isinstance(result.get("cleanup"), dict):
        cleanup = result["cleanup"]
        compact["cleanup"] = {
            "applied_count": cleanup.get("applied_count", 0),
            "candidate_count": cleanup.get("candidate_count", 0),
        }
    if isinstance(result.get("result_update"), dict):
        result_update = result["result_update"]
        compact["result_update"] = {
            "request_count": result_update.get("request_count", 0),
            "selected_count": result_update.get("selected_count", 0),
        }
    return compact


def operator_inbox_counts(inbox: dict[str, Any]) -> dict[str, int]:
    """Return counts for the compact operator inbox."""

    keys = (
        "system_blockers",
        "system_actions",
        "safe_fix_candidates",
        "new_findings",
        "approval_packages",
        "close_candidates",
    )
    return {key: len(inbox.get(key) or []) for key in keys}


def operator_json_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a compact heartbeat payload that omits nested sub-action notifications."""

    inbox = payload.get("operator_inbox") if isinstance(payload.get("operator_inbox"), dict) else {}
    compact: dict[str, Any] = {
        "ok": payload.get("ok", True),
        "mutated": bool(payload.get("mutated")),
        "action": payload.get("action", ""),
        "action_count": int(payload.get("action_count") or len(payload.get("actions") or [])),
        "operator_message": payload.get("operator_message", ""),
        "codex_app_message": payload.get("codex_app_message", ""),
        "gmail_status_line": payload.get("gmail_status_line", ""),
        "gmail_summary": payload.get("gmail_summary") if isinstance(payload.get("gmail_summary"), dict) else None,
        "current_state": payload.get("current_state") if isinstance(payload.get("current_state"), dict) else {},
        "digest_counts": payload.get("digest_counts", {}),
        "operator_inbox_counts": operator_inbox_counts(inbox),
        "phase_timings": payload.get("phase_timings") if isinstance(payload.get("phase_timings"), dict) else {},
        "report_path": payload.get("report_path") or "",
        "state_reference": RUNTIME_STATE_REFERENCE,
    }
    if isinstance(payload.get("final_refresh"), dict):
        compact["final_refresh"] = payload["final_refresh"]
    actions = payload.get("actions")
    if isinstance(actions, list):
        compact["actions"] = [compact_operator_action(action) for action in actions if isinstance(action, dict)]
    selected_item = compact_operator_item(payload.get("selected_item") if isinstance(payload.get("selected_item"), dict) else None)
    if selected_item:
        compact["selected_item"] = selected_item
    return compact


def control_plane_operator_message(action: str, item: dict[str, Any] | None, dispatch_result: dict[str, Any] | None) -> str:
    """Return a natural Japanese explanation of what the control plane did."""

    if action == "multi_action" and item:
        actions = item.get("actions") or []
        dispatch_count = 0
        decision_count = 0
        release_count = 0
        sync_count = 0
        commit_count = 0
        would_commit_count = 0
        result_count = 0
        result_request_count = 0
        cleanup_count = 0
        infra_failed_count = 0
        merge_resolution_count = 0
        release_preflight_failed_count = 0
        for result in actions:
            result_action = result.get("action")
            if result_action == "dispatch_batch":
                dispatch_count += int(result.get("dispatch_count") or 0)
            elif result_action in {"dispatch_pending", "queue_and_dispatch", "queue_and_dispatch_fix", "queue_and_dispatch_discovery"}:
                dispatch_count += 1
            elif result_action == "queue_and_dispatch_decision":
                decision_count += 1
            elif result_action == "dispatch_merge_resolution":
                merge_resolution_count += 1
            elif result_action == "dispatch_release":
                runner_status = str(result.get("worker_run_status") or (result.get("dispatch") or {}).get("runner_status") or "")
                if runner_status == WORKER_NETWORK_PREFLIGHT_FAILED:
                    release_preflight_failed_count += 1
                else:
                    release_count += 1
            elif result_action == "worker_sync":
                result_count += len((result.get("sync") or {}).get("synced") or [])
            elif result_action in {"request_worker_result", "request_worker_result_update"}:
                result_request_count += 1
            elif result_action == "operator_approval_dispatch":
                dispatch_count += 1
            elif result_action == "worker_cleanup":
                cleanup_count += int(result.get("applied_count") or 0)
            elif result_action == "housekeeping":
                cleanup_count += int((result.get("cleanup") or {}).get("applied_count") or 0)
                result_request_count += int((result.get("result_update") or {}).get("request_count") or 0)
            elif result_action == "worker_infra_failed":
                infra_failed_count += int((result.get("selected_item") or {}).get("failure_count") or 0)
            elif result_action in {"canonical_auto_commit", "product_worktree_auto_commit"}:
                auto_commit = result.get("auto_commit") or {}
                commit_count += len(auto_commit.get("commits") or [])
                would_commit_count += int(auto_commit.get("would_commit_count") or 0)
            elif result_action in {"product_worktree_sync", "product_worktree_integrate"}:
                sync_count += 1
        parts: list[str] = []
        if result_count:
            parts.append(f"worker result {result_count} 件の取り込み")
        if result_request_count:
            parts.append(f"不足または古い result JSON を {result_request_count} 件依頼")
        if cleanup_count:
            parts.append(f"終了済み worker thread を {cleanup_count} 件整理")
        if infra_failed_count:
            parts.append(f"worker runner の作業前/完了前失敗を {infra_failed_count} 件検出")
        if commit_count:
            parts.append(f"未コミット変更を {commit_count} 件 commit")
        if would_commit_count:
            parts.append(f"未コミット変更 {would_commit_count} group の commit 予定を確認")
        if sync_count:
            parts.append("worktree の同期または統合を実行")
        if merge_resolution_count:
            parts.append(f"重なった変更の統合調査 worker を {merge_resolution_count} 件起動")
        if release_preflight_failed_count:
            parts.append(f"staging release を network preflight で {release_preflight_failed_count} 件停止")
        if release_count:
            parts.append(f"staging release worker runner を {release_count} 件予約")
        if decision_count:
            parts.append(f"判断用 worker runner を {decision_count} 件予約")
        if dispatch_count:
            parts.append(f"調査/修正 worker runner を {dispatch_count} 件予約")
        if not parts:
            parts.append("状態を確認")
        reserved_worker_count = result_request_count + merge_resolution_count + release_count + decision_count + dispatch_count
        followup = (
            "予約した worker は待たずに裏で進め、次回 heartbeat で thread 開始・result JSON・完了状態を確認します。"
            if reserved_worker_count
            else "worker 作業を新たに予約したわけではありません。次回 heartbeat で状態を再確認します。"
        )
        return (
            f"今回の heartbeat では {len(actions)} 件の control-plane 処理を進めました。"
            + "、".join(parts)
            + f"しました。{followup}"
        )
    if action == "canonical_auto_commit" and item:
        commit_count = int(item.get("commit_count") or 0)
        blocked_count = int(item.get("blocked_count") or 0)
        return (
            f"canonical checkout に残っていた未コミット変更を {commit_count} 件 commit しました。"
            f"判断が必要そうな変更は {blocked_count} 件残してあります。"
            "未コミットのまま deploy するのではなく、次の heartbeat で worktree 同期や staging 候補の確認に進めます。"
        )
    if action == "product_worktree_auto_commit" and item:
        commit_count = int(item.get("commit_count") or 0)
        blocked_count = int(item.get("blocked_count") or 0)
        return (
            f"automation product worktree に残っていた未コミット変更を {commit_count} 件 commit しました。"
            f"判断が必要そうな変更は {blocked_count} 件残してあります。"
            "次の heartbeat で develop への統合や staging release 候補の確認に進めます。"
        )
    if action == "product_worktree_integrate" and item:
        return (
            "worker が worktree 側で作った commit を develop に取り込みました。"
            "次の heartbeat では、取り込んだ内容を staging に出せるかどうかを確認します。"
        )
    if action == "product_worktree_sync" and item:
        return (
            "automation product worktree を canonical develop の最新状態に合わせました。"
            "これで worker は古いソースではなく、いまの develop を前提に調査や修正を進められます。"
        )
    if action == "worker_cleanup" and item:
        archived = int(item.get("applied_count") or 0)
        candidates = int(item.get("candidate_count") or 0)
        return (
            f"終了済みまたは閉じられる worker thread を確認し、{archived} 件を整理しました。"
            f"今回見つかった archive 候補は {candidates} 件です。"
            "判断待ちや実行中の thread は残しています。"
        )
    if action == "worker_infra_failed" and item:
        failure_count = int(item.get("failure_count") or 0)
        failures = item.get("failures") or []
        first_phase = str((failures[0] or {}).get("worker_failure_phase") or "worker_runner_failed") if failures else "worker_runner_failed"
        return (
            f"前回予約した worker runner のうち {failure_count} 件が、作業結果を出す前に失敗しました。"
            f"最初の失敗分類は {first_phase} です。"
            "これは route2048 の調査・修正・deploy が失敗したという意味ではなく、"
            "Codex CLI runner 側の実行基盤の失敗として扱います。"
        )
    if action == "housekeeping" and item:
        archived = int(item.get("applied_count") or 0)
        result_updates = int(item.get("result_update_count") or 0)
        candidates = int(item.get("candidate_count") or 0)
        update_candidates = int(item.get("result_update_candidate_count") or 0)
        return (
            "worker thread の整理を通常処理とは別枠で実行しました。"
            f"archive 済みは {archived} 件、archive 候補は {candidates} 件、"
            f"古い result JSON の更新依頼は {result_updates} 件、更新候補は {update_candidates} 件です。"
            "この整理だけで heartbeat は止めず、続けて同期・統合・探索を進めます。"
        )
    if action == "operator_approval_dispatch" and item:
        return (
            f"control-plane スレッドで承認された {item.get('approval_package_title') or item.get('title') or '判断package'} を、"
            "該当 worker に続行依頼しました。worker は承認された範囲だけを扱い、範囲外に広がる場合は再度止まります。"
        )
    if action == "operator_approval_waiting" and item:
        return (
            f"{item.get('approval_package_title') or item.get('title') or '判断package'} は、すでに worker に渡されています。"
            "次回 heartbeat で result を回収します。"
        )
    if action == "product_worktree_sync_blocked" and item:
        blockers = item.get("blockers") or []
        detail = f" 理由は {str(blockers[0])} です。" if blockers else ""
        return (
            "automation product worktree を最新化しようとしましたが、安全確認で止めました。"
            f"{detail}未コミット変更や worktree 側の先行 commit を整理できれば、次の heartbeat で再開できます。"
        )
    if action == "release_candidate" and item:
        return (
            "develop に staging へ出せる候補が見つかりました。"
            "まだ deploy はしていません。staging deploy lane が許可されていれば、次に release worker へ渡します。"
        )
    if action == "release_blocked" and item:
        blockers = item.get("blockers") or []
        detail = f" 最初の blocker は {str(blockers[0])} です。" if blockers else ""
        return (
            "staging deploy の候補は見つかりましたが、release gate で止めました。"
            f"{detail}staging の先行 commit や deploy check を整理してから再開します。"
        )
    if action == "approval_needed":
        return (
            f"判断待ちの finding が {approval_needed_count()} 件あります。"
            "これらは勝手に修正せず保留しつつ、他に安全に進められる調査や結果回収があれば続けます。"
        )
    if action == "no_op":
        return "今回は新しく進められる安全な作業がありませんでした。次の heartbeat でまた状態を確認します。"
    if item and dispatch_result:
        title = str(item.get("title") or item.get("id") or "対象の作業")
        owner_area = str(item.get("dispatch_owner_area") or item.get("owner_area") or "unknown")
        reused = bool(dispatch_result.get("reused_existing_worker"))
        runner_status = str(dispatch_result.get("runner_status") or "")
        if action == "request_worker_result":
            return (
                f"前回の {title} について、worker の result JSON がまだ見つからなかったため、"
                "同じ worker に結果の書き出しだけを依頼しました。"
            )
        if action == "request_worker_result_update":
            return (
                f"{title} は会話上は完了していそうですが、result JSON が古いままでした。"
                "同じ worker thread に、実際の完了内容に合わせて result JSON を更新するよう依頼しました。"
            )
        if action == "dispatch_release":
            if runner_status == WORKER_NETWORK_PREFLIGHT_FAILED:
                return (
                    "staging deploy の候補は見つかりましたが、release worker は起動していません。"
                    "network preflight が通らなかったため、設定または到達性を直してから再開します。"
                )
            return (
                "staging deploy の作業を release worker runner に予約しました。"
                "まだ deploy 成功ではありません。次の heartbeat で thread 開始、result JSON、smoke 結果を確認します。"
            )
        worker_phrase = "既存" if reused else "新しい"
        progress_phrase = (
            "runner は裏で進むので、control-plane は作業開始と完了を次回 heartbeat で確認します。"
            if runner_status == "running"
            else "worker の実行結果は記録済みです。"
        )
        return (
            f"今回は {title} を {owner_area} 領域の{worker_phrase} worker runner に予約しました。"
            f"{progress_phrase}次の heartbeat で結果を拾い、修正できるものか、判断が必要なものかを知らせます。"
        )
    return ""


def notification_body(action: str, item: dict[str, Any] | None, dispatch_result: dict[str, Any] | None, report: Path) -> str:
    """Return the Japanese notification body."""

    operator_message = control_plane_operator_message(action, item, dispatch_result)
    if operator_message and action != "worker_sync":
        followup = (
            "判断や承認が必要な場合は、このメールではなく Codex App の該当スレッドで返してください。"
            if action in {"approval_needed", "dispatch_pending", "queue_and_dispatch", "queue_and_dispatch_fix", "queue_and_dispatch_discovery", "queue_and_dispatch_decision", "dispatch_merge_resolution", "dispatch_release", "request_worker_result", "request_worker_result_update", "release_candidate", "release_blocked", "worker_infra_failed", "multi_action"}
            else "詳しい状態は Codex App の表示と JSON 状態に残しています。"
        )
        sections = [operator_message]
        if action in {"approval_needed", "no_op"} or multi_action_is_idle_digest(action, item):
            sections.append(control_plane_digest_text())
        sections.extend([runtime_reference_line(report), followup])
        return "\n\n".join(sections)

    if action == "canonical_auto_commit" and item:
        commits = item.get("commits") or []
        commit_lines = "\n".join(f"- {commit.get('group', '-')}: {str(commit.get('commit', ''))[:12]}" for commit in commits) or "- none"
        blocked_count = item.get("blocked_count", 0)
        return "\n\n".join(
            [
                "route2048 自動化が canonical checkout の未コミット変更を auto-commit しました。",
                commit_lines,
                f"保留された高リスク/要判断の dirty entry: {blocked_count}",
                "未コミットを直接 deploy せず、次回以降の heartbeat で worktree sync / integration / staging release を進めます。",
                runtime_reference_line(report),
            ]
        )
    if action == "product_worktree_auto_commit" and item:
        commits = item.get("commits") or []
        commit_lines = "\n".join(f"- {commit.get('group', '-')}: {str(commit.get('commit', ''))[:12]}" for commit in commits) or "- none"
        blocked_count = item.get("blocked_count", 0)
        return "\n\n".join(
            [
                "route2048 自動化が automation product worktree の未コミット変更を commit しました。",
                commit_lines,
                f"保留された高リスク/要判断の dirty entry: {blocked_count}",
                "次回以降の heartbeat で develop 統合、staging release 候補評価へ進みます。canonical checkout に未コミットが残っていても、統合対象パスと重ならなければ統合できます。",
                runtime_reference_line(report),
            ]
        )
    if action == "product_worktree_integrate" and item:
        return "\n\n".join(
            [
                "route2048 自動化が worker の product worktree commit を develop に統合しました。",
                "\n".join(
                    [
                        f"before product: {str(item.get('product_head', '-'))[:12]}",
                        f"after develop: {str(item.get('source_head', '-'))[:12]}",
                        f"product_ahead: {item.get('product_ahead', '-')}",
                    ]
                ),
                "次回以降の heartbeat は staging release 候補を評価します。",
                runtime_reference_line(report),
            ]
        )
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
                runtime_reference_line(report),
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
                runtime_reference_line(report),
            ]
        )
        return "\n\n".join(sections)
    if action == "worker_sync" and item:
        message = worker_result_user_message(item)
        decision_note = (
            "判断や承認が必要な場合は、このメールではなく Codex App の該当スレッドで返してください。"
            if item.get("queue_status") == "needs_user"
            else "詳しい検証内容は worker result JSON と queue 状態に残しています。"
        )
        if item.get("kind") == "staging_release" or str(item.get("workorder_id", "")).startswith("release-staging-"):
            return "\n\n".join(
                [
                    message,
                    runtime_reference_line(report),
                    decision_note,
                ]
            )
        return "\n\n".join(
            [
                message,
                runtime_reference_line(report),
                decision_note,
            ]
        )
    if action in {"operator_approval_dispatch", "operator_approval_waiting"} and item:
        package_title = str(item.get("approval_package_title") or item.get("title") or "判断package")
        source_count = len(item.get("source_queue_ids") or []) + len(item.get("source_proposal_ids") or [])
        state_line = "該当 worker に続行依頼しました。" if action == "operator_approval_dispatch" else "すでに worker に渡されており、完了待ちです。"
        return "\n\n".join(
            [
                f"control-plane スレッドの承認を受けて、{package_title} を処理対象にしました。",
                f"{source_count} 件を同じ判断単位として扱います。{state_line}",
                "worker は承認された package の範囲だけを扱い、範囲外に広がる場合は再度止まります。",
                runtime_reference_line(report),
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
                runtime_reference_line(report),
            ]
        )
    if action == "release_blocked" and item:
        blockers = item.get("blockers") or []
        blocker_lines = "\n".join(f"- {blocker}" for blocker in blockers) or "- blocker details missing"
        return "\n\n".join(
            [
                "route2048 自動化は staging deploy 候補を検出しましたが、release gate で停止しました。",
                blocker_lines,
                "staging の先行 commit、release target checkout、または deployctl gate を整理してください。未コミットだけなら isolated release からは除外されます。",
                runtime_reference_line(report),
            ]
        )
    if action == "approval_needed":
        return "\n\n".join(
            [
                f"route2048 自動化には、判断待ち finding が {approval_needed_count()} 件あります。",
                "判断待ちの finding は個別に保留し、他に安全な worker result 回収や low/medium finding があれば継続します。",
                "Gmail返信での承認は処理されません。判断や承認は Codex App の control-plane スレッドで行ってください。",
                runtime_reference_line(report),
            ]
        )
    if not item or not dispatch_result:
        return "\n\n".join(
            [
                "route2048 自動化は今回、自動で進められる対象を見つけませんでした。",
                runtime_reference_line(report),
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
            runtime_reference_line(report),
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
        return {
            "ok": True,
            "delivery": {"ok": True, "status": "skipped", "reason": "no useful status change"},
            "delivery_status": "skipped",
            "message_id": "",
            "send_requested": send,
            "sent": False,
            "sent_at": "",
            "thread_id": "",
        }
    subject = notification_subject(action, item, dispatch_result)
    body = notification_body(action, item, dispatch_result, report)
    fingerprint = notification_fingerprint(action, item, report)
    previous_delivery = notification_sent_entry(fingerprint)
    deduped = bool(previous_delivery) and not force
    result: dict[str, Any] = {
        "ok": True,
        "body_preview": body[:2000],
        "deduped": deduped,
        "fingerprint": fingerprint,
        "message_id": "",
        "previous_message_id": "",
        "previous_sent_at": "",
        "recipient_configured": bool(to_address),
        "report": workspace_relative(report),
        "send_requested": send,
        "sent": False,
        "sent_at": "",
        "subject": subject,
        "thread_id": "",
    }
    if deduped:
        result["delivery_status"] = "deduped"
        result["previous_message_id"] = str(previous_delivery.get("message_id") or "")
        result["previous_sent_at"] = str(previous_delivery.get("sent_at") or "")
        result["message_id"] = str(previous_delivery.get("message_id") or "")
        result["thread_id"] = str(previous_delivery.get("thread_id") or "")
        result["delivery"] = {"ok": True, "status": "deduped", "reason": "same notification already sent"}
        return result
    if not send:
        result["delivery_status"] = "dry_run"
        result["delivery"] = {"ok": True, "status": "dry_run", "reason": "pass --send-gmail to deliver via Gmail"}
        return result
    try:
        configure_gmail_transport_env()
        opsctl = load_opsctl()
        recipient = to_address or opsctl.gmail_recipient_header()
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        result.update(
            {
                "ok": False,
                "delivery_status": "failed",
                "delivery": {
                    "ok": False,
                    "status": "failed",
                    "reason": "Gmail transport setup failed",
                    "error": error,
                },
                "error": error,
                "reason": "Gmail transport setup failed",
                "recipient_configured": bool(to_address),
            }
        )
        return result
    result["recipient_configured"] = bool(recipient)
    if not recipient:
        error = "Gmail recipient is required. Set --to, ROUTE2048_OPS_GMAIL_TO, or deploy/ops Gmail config."
        result.update(
            {
                "ok": False,
                "delivery_status": "failed",
                "delivery": {
                    "ok": False,
                    "status": "failed",
                    "reason": error,
                    "error": error,
                },
                "error": error,
                "reason": error,
            }
        )
        return result
    try:
        delivery = opsctl.send_gmail_message(
            to_address=recipient,
            subject=subject,
            body=body,
            html_body=html_body_from_text(body, subject=subject),
        )
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        result.update(
            {
                "ok": False,
                "delivery_status": "failed",
                "delivery": {
                    "ok": False,
                    "status": "failed",
                    "reason": "Gmail send failed",
                    "error": error,
                },
                "error": error,
                "reason": "Gmail send failed",
            }
        )
        return result
    result["delivery"] = delivery
    sent_at = now_iso()
    message_id = str(delivery.get("message_id") or "")
    thread_id = str(delivery.get("thread_id") or "")
    sent = bool(delivery.get("ok") and message_id)
    result["delivery_status"] = "sent" if sent else "send_returned_without_message_id"
    result["message_id"] = message_id
    result["sent"] = sent
    result["sent_at"] = sent_at if sent else ""
    result["thread_id"] = thread_id
    update_notification_state(
        fingerprint,
        {
            "delivery_status": result["delivery_status"],
            "message_id": delivery.get("message_id"),
            "report": workspace_relative(report),
            "sent": sent,
            "sent_at": sent_at if sent else "",
            "subject": subject,
            "thread_id": delivery.get("thread_id"),
        },
    )
    return result


def queue_or_dispatch_merge_resolution(
    status: dict[str, Any],
    args: argparse.Namespace,
    *,
    extra_blockers: list[str] | None = None,
) -> dict[str, Any]:
    """Queue or dispatch a merge-resolution worker for a blocked product integration."""

    queue = read_queue()
    item = queue_item_from_merge_resolution_status(status, extra_blockers)
    existing = matching_merge_resolution_item(queue, item["id"])
    if existing:
        existing = enrich_item_worker_routing(dict(existing))
        if existing.get("status") == "pending":
            return dispatch_queue_item(
                existing,
                args,
                action="dispatch_merge_resolution",
                notes=["Dispatched a pending merge-resolution workorder for overlapping product changes."],
            )
        return {
            "ok": True,
            "mutated": False,
            "action": "product_worktree_merge_resolution_waiting",
            "product_worktree": status,
            "selected_item": existing,
            "reason": f"merge-resolution workorder is already {existing.get('status')}",
        }

    if args.dry_run:
        return {
            "ok": True,
            "mutated": False,
            "action": "dispatch_merge_resolution",
            "product_worktree": status,
            "selected_item": item,
            "workorder_path": workspace_relative(workorder_path_for(item)),
            "worker_prompt_sha256_16": compact_digest(worker_prompt_for_workorder(item, workorder_path_for(item))),
        }

    queue.append(item)
    write_queue(queue)
    return dispatch_queue_item(
        item,
        args,
        action="dispatch_merge_resolution",
        notes=["Queued and dispatched a merge-resolution worker for overlapping product changes."],
    )


def control_housekeeping(args: argparse.Namespace) -> dict[str, Any]:
    """Run non-blocking worker lifecycle cleanup before normal lane selection."""

    if getattr(args, "disable_worker_cleanup", False):
        return {
            "ok": True,
            "mutated": False,
            "action": "housekeeping",
            "disabled": True,
            "cleanup": {"applied_count": 0, "candidate_count": 0},
            "result_update": {"request_count": 0, "selected_count": 0},
        }

    cleanup_args = argparse.Namespace(**vars(args))
    cleanup_args.apply_worker_cleanup = not args.dry_run
    cleanup_payload = worker_cleanup_payload(cleanup_args, write_report=not args.dry_run)
    result_update_payload = request_worker_result_updates_batch(
        cleanup_payload.get("evaluations", []),
        args,
        max_updates=int(getattr(args, "max_result_update_requests", MAX_RESULT_UPDATE_REQUESTS_PER_RUN)),
    )
    selected_item = {
        "id": f"housekeeping-{run_timestamp()}",
        "kind": "housekeeping",
        "owner_area": "control-plane",
        "status": "completed" if (cleanup_payload.get("applied_count") or result_update_payload.get("request_count")) else "checked",
        "title": "Worker housekeeping",
        "applied_count": cleanup_payload.get("applied_count", 0),
        "candidate_count": cleanup_payload.get("candidate_count", 0),
        "result_update_count": result_update_payload.get("request_count", 0),
        "result_update_candidate_count": result_update_payload.get("selected_count", 0),
    }
    return {
        "ok": True,
        "mutated": bool(cleanup_payload.get("mutated") or result_update_payload.get("mutated")),
        "action": "housekeeping",
        "cleanup": {
            "applied": cleanup_payload.get("applied", []),
            "applied_count": cleanup_payload.get("applied_count", 0),
            "archive_candidates": cleanup_payload.get("archive_candidates", []),
            "candidate_count": cleanup_payload.get("candidate_count", 0),
            "report_path": cleanup_payload.get("report_path"),
            "semantic_cleanup": cleanup_payload.get("semantic_cleanup", {}),
        },
        "dispatches": result_update_payload.get("requested", []),
        "dry_run": args.dry_run,
        "result_update": result_update_payload,
        "selected_item": selected_item,
    }


def control_run_one_step(args: argparse.Namespace) -> dict[str, Any]:
    """Run one control-plane lane step."""

    refresh_payload = {"mutated": False, "refreshed": [], "workers": load_workers()} if args.dry_run else refresh_worker_runs()
    queue = read_queue()
    completed_lanes = completed_control_lanes(args)
    queue_changed = sync_queue_worker_run_state(queue, refresh_payload["workers"])
    if not args.dry_run:
        queue_changed = supersede_stale_release_items(queue, env=args.deploy_env) or queue_changed
        stale_decisions = reconcile_stale_decision_queue_items(queue)
        queue_changed = stale_decisions["mutated"] or queue_changed
    else:
        stale_decisions = {"mutated": False, "changed": [], "changed_count": 0}
    workers_changed = reconcile_worker_waiting_state(queue, refresh_payload["workers"]) if not args.dry_run else False
    if queue_changed and not args.dry_run:
        write_queue(queue)
    if workers_changed and not args.dry_run:
        write_json(WORKERS_PATH, refresh_payload["workers"])
    invalid_results = invalid_worker_result_records(queue)
    if invalid_results:
        failure_item = {
            "id": f"worker-result-invalid-{compact_digest(json.dumps([item.get('path') for item in invalid_results], sort_keys=True))}",
            "kind": "worker_infra_failed_batch",
            "owner_area": "control-plane",
            "status": "needs_retry",
            "title": "Worker result JSON schema failures",
            "failure_count": len(invalid_results),
            "failures": [
                {
                    "id": item.get("workorder_id"),
                    "title": item.get("title"),
                    "worker_failure_phase": "invalid_worker_result",
                    "worker_infra_error": item.get("error"),
                    "result_path": item.get("path"),
                    "session_id": "",
                }
                for item in invalid_results
            ],
        }
        if args.dry_run:
            return {
                "ok": True,
                "mutated": False,
                "action": "worker_infra_failed",
                "selected_item": failure_item,
            }
        reported_items = mark_invalid_worker_results_reported(queue, invalid_results)
        write_queue(queue)
        notes = [
            "Worker result JSON failed schema validation before it could be synced.",
            "This is treated as an automation worker/result-contract failure, not a product failure.",
        ]
        report = write_run_report("worker_result_invalid", failure_item, None, notes)
        notification = notify_gmail(
            action="worker_infra_failed",
            item=failure_item,
            dispatch_result=None,
            report=report,
            send=args.send_gmail,
            force=args.force_notify,
            to_address=args.to,
        )
        if reported_items:
            write_queue(queue)
        return {
            "ok": True,
            "mutated": True,
            "action": "worker_infra_failed",
            "notification": notification,
            "report_path": workspace_relative(report),
            "selected_item": failure_item,
        }
    unsynced_paths = unsynced_result_paths(queue)
    if unsynced_paths and "worker_sync" not in completed_lanes:
        sync_args = argparse.Namespace(
            dry_run=args.dry_run,
            force_sync=False,
            result_file=None,
            result_files=[str(path) for path in unsynced_paths],
            workorder_id=None,
            write_report=not args.dry_run,
        )
        sync_payload = worker_sync(sync_args)
        notification_item = worker_sync_notification_item(sync_payload)
        if args.dry_run:
            return {
                "ok": True,
                "mutated": False,
                "action": "worker_sync",
                "result_paths": [workspace_relative(path) for path in unsynced_paths],
                "sync": sync_payload,
            }
        report = resolve_control_path(sync_payload["report_path"]) if sync_payload.get("report_path") else write_worker_sync_report(
            sync_payload["synced"],
            sync_payload["skipped"],
            sync_payload["missing"],
        )
        notification = notify_gmail(
            action="worker_sync",
            item=notification_item,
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
    infra_failures = unreported_worker_infra_failures(queue)
    if infra_failures:
        failure_item = {
            "id": f"worker-infra-failed-{compact_digest(json.dumps([item.get('id') for item in infra_failures], sort_keys=True))}",
            "kind": "worker_infra_failed_batch",
            "owner_area": "control-plane",
            "status": "needs_retry",
            "title": "Worker runners failed before completing work",
            "failure_count": len(infra_failures),
            "failures": [
                {
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "worker_run_id": item.get("worker_run_id"),
                    "worker_failure_phase": item.get("worker_failure_phase"),
                    "worker_infra_error": item.get("worker_infra_error"),
                    "session_id": item.get("session_id", ""),
                }
                for item in infra_failures
            ],
        }
        if args.dry_run:
            return {
                "ok": True,
                "mutated": False,
                "action": "worker_infra_failed",
                "selected_item": failure_item,
            }
        if mark_worker_infra_failures_reported(queue, infra_failures):
            write_queue(queue)
        notes = [
            "Detached worker runner(s) failed before producing a result JSON.",
            "This is an automation infrastructure failure, not evidence that the product work failed.",
        ]
        report = write_run_report("worker_infra_failed", failure_item, None, notes)
        notification = notify_gmail(
            action="worker_infra_failed",
            item=failure_item,
            dispatch_result=None,
            report=report,
            send=args.send_gmail,
            force=args.force_notify,
            to_address=args.to,
        )
        return {
            "ok": True,
            "mutated": True,
            "action": "worker_infra_failed",
            "notification": notification,
            "report_path": workspace_relative(report),
            "selected_item": failure_item,
        }
    if not getattr(args, "disable_worker_cleanup", False):
        cleanup_args = argparse.Namespace(**vars(args))
        cleanup_args.apply_worker_cleanup = not args.dry_run
        cleanup_payload = worker_cleanup_payload(cleanup_args, write_report=not args.dry_run)
        if cleanup_payload["candidate_count"]:
            cleanup_item = {
                "id": f"worker-cleanup-{compact_digest(json.dumps([item.get('session_id') for item in cleanup_payload['archive_candidates']], sort_keys=True))}",
                "kind": "worker_cleanup",
                "owner_area": "control-plane",
                "status": "completed" if cleanup_payload["applied_count"] else "preview",
                "title": "Worker lifecycle cleanup",
                "applied_count": cleanup_payload["applied_count"],
                "candidate_count": cleanup_payload["candidate_count"],
            }
            if args.dry_run:
                return {
                    "ok": True,
                    "mutated": False,
                    "action": "worker_cleanup",
                    "archive_candidates": cleanup_payload["archive_candidates"],
                    "candidate_count": cleanup_payload["candidate_count"],
                    "selected_item": cleanup_item,
                }
            report = resolve_control_path(cleanup_payload["report_path"]) if cleanup_payload.get("report_path") else write_worker_cleanup_report(
                cleanup_payload["evaluations"],
                cleanup_payload["applied"],
                dry_run=False,
            )
            notification = notify_gmail(
                action="worker_cleanup",
                item=cleanup_item,
                dispatch_result=None,
                report=report,
                send=args.send_gmail,
                force=args.force_notify,
                to_address=args.to,
            )
            return {
                "ok": True,
                "mutated": cleanup_payload["mutated"],
                "action": "worker_cleanup",
                "applied_count": cleanup_payload["applied_count"],
                "archive_candidates": cleanup_payload["archive_candidates"],
                "candidate_count": cleanup_payload["candidate_count"],
                "notification": notification,
                "report_path": workspace_relative(report),
                "selected_item": cleanup_item,
            }
        result_update = semantic_result_update_evaluation(cleanup_payload.get("evaluations", []))
        if result_update:
            return request_worker_result_update(result_update, args)
    item = dispatched_without_result_item(queue)
    if item:
        item = enrich_item_worker_routing(item)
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
        allow_product_commit = item.get("kind") in {"legacy_finding_fix", APPROVAL_PACKAGE_WORKORDER_KIND}
        allow_merge_resolution = item.get("kind") == MERGE_RESOLUTION_KIND
        dispatch_args = argparse.Namespace(
            allow_merge_resolution=allow_merge_resolution,
            allow_product_commit=allow_product_commit,
            allow_staging_release=item.get("kind") == "staging_release",
            approval_policy=args.approval_policy,
            display_name=item.get("display_name") or display_name_for_item(item),
            dry_run=False,
            no_reuse=False,
            conflict_key=item["conflict_key"],
            owner_area=item["dispatch_owner_area"],
            prompt=prompt,
            sandbox=args.sandbox,
            timeout_seconds=args.timeout_seconds,
            wait_workers=args.wait_workers,
            worker_lane=item["dispatch_worker_lane"],
            workorder_id=item["id"],
        )
        dispatch_result = worker_dispatch(dispatch_args)
        item["attempts"] = int(item.get("attempts", 0)) + 1
        item["conflict_key"] = item["conflict_key"]
        item["dispatch_worker_lane"] = item["dispatch_worker_lane"]
        item["display_name"] = dispatch_result["display_name"]
        item["result_request_attempts"] = int(item.get("result_request_attempts", 0)) + 1
        item["result_requested_at"] = now_iso()
        item["reused_existing_worker"] = dispatch_result["reused_existing_worker"]
        item["session_id"] = dispatch_result["session_id"]
        item["status"] = "result_requested"
        item["updated_at"] = now_iso()
        item["worker_run_status"] = dispatch_result.get("runner_status", "completed")
        item["worker_start_state"] = dispatch_result.get("worker_start_state", "")
        item["worker_run_id"] = dispatch_result.get("dispatch", {}).get("runner_run_id", "")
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
            "worker_run_status": dispatch_result.get("runner_status", ""),
            "worker_start_state": dispatch_result.get("worker_start_state", ""),
            "workorder_path": workspace_relative(workorder_path),
        }

    approval_decision, approval_package = next_operator_approval_decision(
        build_approval_packages(queue),
        persist_judgment=not args.dry_run,
    )
    if approval_decision and approval_package:
        return dispatch_operator_approval_package(args, approval_decision, approval_package)

    completed_lanes = completed_control_lanes(args)

    auto_status = auto_commit_status()
    if (
        auto_status.get("committable")
        and not getattr(args, "disable_auto_commit", False)
        and "canonical_auto_commit" not in completed_lanes
    ):
        auto_item = {
            "id": f"canonical-auto-commit-{compact_digest(json.dumps(auto_status.get('dirty_files', []), ensure_ascii=False, sort_keys=True))}",
            "kind": "canonical_auto_commit",
            "status": "pending",
            "display_name": display_name_for_owner("control-plane", "canonical checkout auto-commit"),
            "owner_area": "control-plane",
            "title": "Auto-commit canonical checkout changes",
            "commit_count": 0,
            "blocked_count": len(auto_status.get("blocked_entries") or []),
        }
        if args.dry_run:
            auto_status = {**auto_status, "would_commit_count": auto_commit_group_count(auto_status)}
            auto_item["commit_count"] = auto_status["would_commit_count"]
            auto_item["status"] = "would_commit"
            return {
                "ok": True,
                "mutated": False,
                "action": "canonical_auto_commit",
                "auto_commit": auto_status,
                "selected_item": auto_item,
            }
        auto_report = report_path("canonical-auto-commit.md")
        auto_result = execute_auto_commit(auto_status, workspace_relative(auto_report))
        skipped_count = len(auto_result.get("skipped_groups") or [])
        auto_item["status"] = "committed" if auto_result["commits"] and not skipped_count else "partial" if auto_result["commits"] else "blocked"
        auto_item["commits"] = auto_result["commits"]
        auto_item["commit_count"] = len(auto_result["commits"])
        auto_item["blocked_count"] = len(auto_status.get("blocked_entries") or []) + skipped_count
        auto_item["skipped_count"] = skipped_count
        record_auto_commit("canonical_auto_commit", auto_status, auto_result)
        write_auto_commit_report(auto_report, auto_status, auto_result)
        notification = notify_gmail(
            action="canonical_auto_commit",
            item=auto_item,
            dispatch_result=None,
            report=auto_report,
            send=args.send_gmail,
            force=args.force_notify,
            to_address=args.to,
        )
        return {
            "ok": True,
            "mutated": bool(auto_result["commits"]),
            "action": "canonical_auto_commit",
            "auto_commit": auto_result,
            "notification": notification,
            "report_path": workspace_relative(auto_report),
            "selected_item": auto_item,
        }
    if auto_status.get("blocked"):
        record_auto_commit("canonical_auto_commit_blocked_entries", auto_status)

    product_auto_status = product_worktree_auto_commit_status()
    if (
        product_auto_status.get("committable")
        and not getattr(args, "disable_auto_commit", False)
        and "product_worktree_auto_commit" not in completed_lanes
    ):
        product_auto_item = {
            "id": f"product-worktree-auto-commit-{compact_digest(json.dumps(product_auto_status.get('dirty_files', []), ensure_ascii=False, sort_keys=True))}",
            "kind": "product_worktree_auto_commit",
            "status": "pending",
            "display_name": display_name_for_owner("control-plane", "automation worktree auto-commit"),
            "owner_area": "control-plane",
            "title": "Auto-commit automation product worktree changes",
            "commit_count": 0,
            "blocked_count": len(product_auto_status.get("blocked_entries") or []),
        }
        if args.dry_run:
            product_auto_status = {
                **product_auto_status,
                "would_commit_count": auto_commit_group_count(product_auto_status),
            }
            product_auto_item["commit_count"] = product_auto_status["would_commit_count"]
            product_auto_item["status"] = "would_commit"
            return {
                "ok": True,
                "mutated": False,
                "action": "product_worktree_auto_commit",
                "auto_commit": product_auto_status,
                "selected_item": product_auto_item,
            }
        product_auto_report = report_path("product-worktree-auto-commit.md")
        product_auto_result = execute_product_worktree_auto_commit(product_auto_status, workspace_relative(product_auto_report))
        skipped_count = len(product_auto_result.get("skipped_groups") or [])
        product_auto_item["status"] = "committed" if product_auto_result["commits"] and not skipped_count else "partial" if product_auto_result["commits"] else "blocked"
        product_auto_item["commits"] = product_auto_result["commits"]
        product_auto_item["commit_count"] = len(product_auto_result["commits"])
        product_auto_item["blocked_count"] = len(product_auto_status.get("blocked_entries") or []) + skipped_count
        product_auto_item["skipped_count"] = skipped_count
        record_product_worktree_auto_commit("product_worktree_auto_commit", product_auto_status, product_auto_result)
        write_auto_commit_report(product_auto_report, product_auto_status, product_auto_result)
        notification = notify_gmail(
            action="product_worktree_auto_commit",
            item=product_auto_item,
            dispatch_result=None,
            report=product_auto_report,
            send=args.send_gmail,
            force=args.force_notify,
            to_address=args.to,
        )
        return {
            "ok": True,
            "mutated": bool(product_auto_result["commits"]),
            "action": "product_worktree_auto_commit",
            "auto_commit": product_auto_result,
            "notification": notification,
            "report_path": workspace_relative(product_auto_report),
            "selected_item": product_auto_item,
        }
    if product_auto_status.get("blocked"):
        record_product_worktree_auto_commit("product_worktree_auto_commit_blocked_entries", product_auto_status)

    source_branch = release_config(args.deploy_env)["source_branch"]
    sync_status = product_worktree_status(source_branch)
    sync_action = product_sync_action(sync_status)
    if sync_action and "product_worktree_sync" not in completed_lanes:
        sync_item = product_sync_item(sync_status, sync_action)
        if sync_action == "product_worktree_merge_resolution":
            return queue_or_dispatch_merge_resolution(sync_status, args)
        if args.dry_run:
            return {
                "ok": True,
                "mutated": False,
                "action": sync_action,
                "product_worktree": sync_status,
                "selected_item": sync_item,
            }
        if sync_action == "product_worktree_integrate":
            try:
                integration_payload = execute_product_worktree_integration(sync_status)
            except SystemExit as exc:
                record_product_worktree_sync("product_worktree_integrate_needs_merge_resolution", sync_status, {"blockers": [str(exc)]})
                return queue_or_dispatch_merge_resolution(sync_status, args, extra_blockers=[str(exc)])
            sync_item["status"] = "integrated"
            sync_item["source_head"] = integration_payload["after_source_head"]
            sync_item["product_head"] = integration_payload["after_product_head"]
            report = write_product_integration_report(sync_action, sync_item, integration_payload)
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
                "integration": integration_payload,
                "notification": notification,
                "product_worktree": integration_payload["after"],
                "report_path": workspace_relative(report),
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

    merge_pending = pending_merge_resolution_queue_item(queue)
    if merge_pending:
        return dispatch_queue_item(
            merge_pending,
            args,
            action="dispatch_merge_resolution",
            notes=["Dispatched one pending merge-resolution queue item."],
        )

    release_pending = pending_release_queue_item(queue)
    if release_pending:
        return dispatch_queue_item(
            release_pending,
            args,
            action="dispatch_release",
            notes=["Dispatched one pending staging release queue item."],
        )

    release_status_payload, release_item = next_release_candidate(queue, env=args.deploy_env)
    if release_status_payload.get("candidate") and "release" not in completed_lanes:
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
            return dispatch_worker_batch(args)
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

    return dispatch_worker_batch(args)


def control_step_should_continue(result: dict[str, Any]) -> bool:
    """Return whether a multi-action heartbeat should immediately try another lane."""

    action = str(result.get("action") or "")
    if action in {"dispatch_batch", "operator_approval_dispatch", "operator_approval_waiting", "approval_needed", "no_op"}:
        return False
    if action in {"worker_sync", "canonical_auto_commit", "product_worktree_auto_commit", "product_worktree_integrate", "product_worktree_sync", "dispatch_release"}:
        return True
    if action == "product_worktree_sync_blocked":
        return product_sync_blocked_allows_read_only_followup(result)
    if action in {"dispatch_merge_resolution", "product_worktree_merge_resolution_waiting", "product_worktree_integrate_blocked", "release_blocked", "release_candidate", "request_worker_result_update"}:
        return False
    return bool(result.get("mutated"))


def product_sync_blocked_allows_read_only_followup(result: dict[str, Any]) -> bool:
    """Return whether a sync blocker still allows read-only discovery this run."""

    status = result.get("product_worktree") or {}
    blockers = status.get("blockers") if isinstance(status, dict) else []
    if not isinstance(blockers, list) or not blockers:
        return False
    blocker_set = {str(blocker) for blocker in blockers}
    return blocker_set.issubset(PRODUCT_WORKTREE_RELEASE_NON_BLOCKING_BLOCKERS)


def control_lane_key_for_action(action: str) -> str:
    """Return the short-run lane key consumed by an action."""

    if action == "canonical_auto_commit":
        return "canonical_auto_commit"
    if action == "worker_sync":
        return "worker_sync"
    if action == "product_worktree_auto_commit":
        return "product_worktree_auto_commit"
    if action in {"product_worktree_integrate", "product_worktree_sync", "product_worktree_sync_blocked", "product_worktree_integrate_blocked", "product_worktree_merge_resolution_waiting"}:
        return "product_worktree_sync"
    if action in {"dispatch_release", "release_blocked", "release_candidate"}:
        return "release"
    return ""


def completed_control_lanes(args: argparse.Namespace) -> set[str]:
    """Return control lanes already attempted in this heartbeat."""

    lanes = getattr(args, "_completed_control_lanes", [])
    if isinstance(lanes, set):
        return set(lanes)
    if isinstance(lanes, list | tuple):
        return {str(lane) for lane in lanes if lane}
    return set()


def mark_control_lane_completed(args: argparse.Namespace, result: dict[str, Any]) -> None:
    """Remember one-shot lanes so a heartbeat can continue to the next lane."""

    if str(result.get("action") or "") == "product_worktree_sync_blocked" and product_sync_blocked_allows_read_only_followup(result):
        setattr(args, "_read_only_dispatch_only", True)
    lane = control_lane_key_for_action(str(result.get("action") or ""))
    if not lane:
        return
    lanes = completed_control_lanes(args)
    lanes.add(lane)
    setattr(args, "_completed_control_lanes", sorted(lanes))


def control_step_args(args: argparse.Namespace) -> argparse.Namespace:
    """Return args for sub-actions, suppressing per-action Gmail sends."""

    payload = vars(args).copy()
    payload["send_gmail"] = False
    payload["force_notify"] = False
    payload["_completed_control_lanes"] = []
    payload["_read_only_dispatch_only"] = False
    return argparse.Namespace(**payload)


def critical_preflight_pending(args: argparse.Namespace) -> bool:
    """Return whether state/result sync must run before housekeeping or dispatch."""

    queue = read_queue()
    if unsynced_result_paths(queue):
        return True
    if unreported_worker_infra_failures(queue):
        return True
    source_branch = release_config(args.deploy_env)["source_branch"]
    sync_action = product_sync_action(product_worktree_status(source_branch))
    return bool(sync_action)


def housekeeping_args_for_run_once(args: argparse.Namespace) -> argparse.Namespace:
    """Return args for the dedicated housekeeping lane."""

    payload = vars(args).copy()
    payload["send_gmail"] = False
    payload["force_notify"] = False
    payload["disable_worker_cleanup"] = False
    return argparse.Namespace(**payload)


def housekeeping_has_reportable_work(payload: dict[str, Any]) -> bool:
    """Return whether a housekeeping payload should be included in the run actions."""

    cleanup = payload.get("cleanup") or {}
    result_update = payload.get("result_update") or {}
    return bool(
        payload.get("mutated")
        or cleanup.get("candidate_count")
        or result_update.get("selected_count")
    )


def mark_sub_action_notification_previews(actions: list[dict[str, Any]]) -> None:
    """Mark nested action notifications as non-authoritative heartbeat previews."""

    for result in actions:
        notification = result.get("notification")
        if isinstance(notification, dict):
            notification["authoritative_for_run"] = False
            notification["scope"] = "sub_action_preview"


def final_worker_refresh() -> dict[str, Any]:
    """Refresh detached worker state once more before reporting heartbeat output."""

    refresh_payload = refresh_worker_runs()
    workers = refresh_payload["workers"]
    queue = read_queue()
    queue_changed = sync_queue_worker_run_state(queue, workers)
    stale_release_changed = supersede_stale_release_items(queue)
    queue_changed = stale_release_changed or queue_changed
    stale_decision_payload = reconcile_stale_decision_queue_items(queue)
    queue_changed = stale_decision_payload["mutated"] or queue_changed
    waiting_changed = reconcile_worker_waiting_state(queue, workers)
    sessionless_release_changed = retire_sessionless_completed_release_workers(queue, workers)
    if queue_changed:
        write_queue(queue)
    if waiting_changed or sessionless_release_changed:
        write_json(WORKERS_PATH, workers)
    return {
        "mutated": bool(refresh_payload["mutated"] or queue_changed or waiting_changed or sessionless_release_changed),
        "queue_changed": queue_changed,
        "refreshed": refresh_payload["refreshed"],
        "refreshed_count": len(refresh_payload["refreshed"]),
        "sessionless_release_changed": sessionless_release_changed,
        "stale_decision_changed": bool(stale_decision_payload["mutated"]),
        "stale_decisions": stale_decision_payload,
        "stale_release_changed": stale_release_changed,
        "waiting_changed": waiting_changed,
        "worker_registry_changed": bool(refresh_payload["mutated"] or waiting_changed or sessionless_release_changed),
    }


def control_run_once(args: argparse.Namespace) -> dict[str, Any]:
    """Run one heartbeat, allowing short management lanes to advance in sequence."""

    progress = ProgressRecorder(enabled=bool(getattr(args, "progress_jsonl", False)), command="run-once")
    progress.emit(
        "run",
        "start",
        dry_run=bool(args.dry_run),
        max_management_actions=int(args.max_management_actions),
        max_worker_dispatches=int(args.max_worker_dispatches),
    )
    step_args = control_step_args(args)
    step_args.disable_worker_cleanup = True
    housekeeping_args = housekeeping_args_for_run_once(args)

    if args.dry_run:
        actions: list[dict[str, Any]] = []
        housekeeping_checked = False
        for step_index in range(max(1, int(args.max_management_actions))):
            if not housekeeping_checked:
                token = progress.start("critical_preflight", dry_run=True, step=step_index + 1)
                try:
                    preflight_pending = critical_preflight_pending(args)
                except BaseException as exc:
                    progress.fail(token, exc)
                    raise
                progress.end(token, pending=preflight_pending)
                if not preflight_pending:
                    housekeeping_checked = True
                    token = progress.start("housekeeping", dry_run=True, step=step_index + 1)
                    try:
                        housekeeping = control_housekeeping(housekeeping_args)
                    except BaseException as exc:
                        progress.fail(token, exc)
                        raise
                    progress.end(
                        token,
                        mutated=bool(housekeeping.get("mutated")),
                        candidate_count=int((housekeeping.get("cleanup") or {}).get("candidate_count") or 0),
                        result_update_count=int((housekeeping.get("result_update") or {}).get("request_count") or 0),
                    )
                    if housekeeping_has_reportable_work(housekeeping):
                        actions.append(housekeeping)
            token = progress.start("control_step", dry_run=True, step=step_index + 1)
            try:
                next_step = control_run_one_step(step_args)
            except BaseException as exc:
                progress.fail(token, exc)
                raise
            progress.end(token, action=next_step.get("action", ""), mutated=bool(next_step.get("mutated")))
            actions.append(next_step)
            mark_control_lane_completed(step_args, next_step)
            if not control_step_should_continue(next_step):
                break
        payload = {
            "ok": True,
            "mutated": False,
            "action": "multi_action",
            "actions": actions,
            "action_count": len(actions),
            "batch_mode": "housekeeping_preview",
        }
        mark_sub_action_notification_previews(actions)
        payload["max_management_actions"] = args.max_management_actions
        payload["phase_timings"] = progress.summary()
        progress.emit("run", "done", action=payload["action"], action_count=len(actions))
        return payload

    actions: list[dict[str, Any]] = []
    notes: list[str] = []
    housekeeping_checked = False
    for step_index in range(max(1, int(args.max_management_actions))):
        if not housekeeping_checked:
            token = progress.start("critical_preflight", step=step_index + 1)
            try:
                preflight_pending = critical_preflight_pending(args)
            except BaseException as exc:
                progress.fail(token, exc)
                raise
            progress.end(token, pending=preflight_pending)
            if not preflight_pending:
                housekeeping_checked = True
                token = progress.start("housekeeping", step=step_index + 1)
                try:
                    housekeeping = control_housekeeping(housekeeping_args)
                except BaseException as exc:
                    progress.fail(token, exc)
                    raise
                progress.end(
                    token,
                    mutated=bool(housekeeping.get("mutated")),
                    candidate_count=int((housekeeping.get("cleanup") or {}).get("candidate_count") or 0),
                    result_update_count=int((housekeeping.get("result_update") or {}).get("request_count") or 0),
                )
                if housekeeping_has_reportable_work(housekeeping):
                    actions.append(housekeeping)
        token = progress.start("control_step", step=step_index + 1)
        try:
            result = control_run_one_step(step_args)
        except BaseException as exc:
            progress.fail(token, exc)
            raise
        progress.end(
            token,
            action=result.get("action", ""),
            mutated=bool(result.get("mutated")),
            worker_run_status=result.get("worker_run_status", ""),
        )
        actions.append(result)
        mark_control_lane_completed(step_args, result)
        if not control_step_should_continue(result):
            break

    if not actions:
        token = progress.start("final_worker_refresh")
        try:
            final_refresh_payload = final_worker_refresh()
        except BaseException as exc:
            progress.fail(token, exc)
            raise
        progress.end(token, mutated=bool(final_refresh_payload["mutated"]), refreshed_count=final_refresh_payload["refreshed_count"])
        token = progress.start("write_report", action="no_op")
        try:
            report = write_run_report("no_op", None, None, ["No control-plane action was selected."])
        except BaseException as exc:
            progress.fail(token, exc)
            raise
        progress.end(token, report_path=workspace_relative(report))
        token = progress.start("gmail_notification", action="no_op", send=bool(args.send_gmail))
        try:
            notification = notify_gmail(
                action="no_op",
                item=None,
                dispatch_result=None,
                report=report,
                send=args.send_gmail,
                force=args.force_notify,
                to_address=args.to,
            )
        except BaseException as exc:
            progress.fail(token, exc)
            raise
        gmail_summary = gmail_summary_from_notification(notification)
        progress.end(token, delivery_status=str(gmail_summary.get("delivery_status") or ""))
        payload = {
            "ok": True,
            "mutated": bool(final_refresh_payload["mutated"]),
            "action": "no_op",
            "final_refresh": final_refresh_payload,
            "notification": notification,
            "gmail_summary": gmail_summary,
            "report_path": workspace_relative(report),
        }
        payload["phase_timings"] = progress.summary()
        progress.emit("run", "done", action=payload["action"], action_count=0)
        return payload

    if len(actions) >= int(args.max_management_actions) and control_step_should_continue(actions[-1]):
        notes.append(f"Stopped after max_management_actions={args.max_management_actions}; more lanes may remain for the next heartbeat.")

    mark_sub_action_notification_previews(actions)
    token = progress.start("final_worker_refresh")
    try:
        final_refresh_payload = final_worker_refresh()
    except BaseException as exc:
        progress.fail(token, exc)
        raise
    progress.end(token, mutated=bool(final_refresh_payload["mutated"]), refreshed_count=final_refresh_payload["refreshed_count"])
    if final_refresh_payload["mutated"]:
        notes.append(
            "Final worker runner refresh updated "
            f"{final_refresh_payload['refreshed_count']} detached runner state(s) before notification."
        )

    token = progress.start("write_report", action="multi_action", action_count=len(actions))
    try:
        report = write_multi_action_report(actions, notes)
    except BaseException as exc:
        progress.fail(token, exc)
        raise
    progress.end(token, report_path=workspace_relative(report))
    batch_item = {
        "id": f"control-plane-multi-action-{run_timestamp()}",
        "kind": "control_plane_multi_action",
        "owner_area": "control-plane",
        "status": "completed",
        "title": f"{len(actions)} control-plane actions",
        "actions": actions,
    }
    token = progress.start("gmail_notification", action="multi_action", send=bool(args.send_gmail))
    try:
        notification = notify_gmail(
            action="multi_action",
            item=batch_item,
            dispatch_result=None,
            report=report,
            send=args.send_gmail,
            force=args.force_notify,
            to_address=args.to,
        )
    except BaseException as exc:
        progress.fail(token, exc)
        raise
    gmail_summary = gmail_summary_from_notification(notification)
    progress.end(token, delivery_status=str(gmail_summary.get("delivery_status") or ""))
    payload = {
        "ok": True,
        "mutated": any(bool(action.get("mutated")) for action in actions) or bool(final_refresh_payload["mutated"]),
        "action": "multi_action",
        "actions": actions,
        "action_count": len(actions),
        "final_refresh": final_refresh_payload,
        "notification": notification,
        "gmail_summary": gmail_summary,
        "report_path": workspace_relative(report),
    }
    payload["phase_timings"] = progress.summary()
    progress.emit("run", "done", action=payload["action"], action_count=len(actions))
    return payload


def next_worker_batch_item(
    queue: list[dict[str, Any]],
    *,
    discovery_dispatches: int,
    planned_discovery_items: list[dict[str, Any]],
    edit_excluded_routing_keys: set[str],
    fix_excluded_routing_keys: set[str],
    read_excluded_routing_keys: set[str],
    decision_dispatches: int,
    fix_dispatches: int,
    max_decision_dispatches: int,
    max_discovery_dispatches: int,
    max_fix_dispatches: int,
    read_only_dispatch_only: bool = False,
) -> tuple[dict[str, Any] | None, str, list[str], bool]:
    """Select the next worker item for an asynchronous dispatch batch."""

    if not read_only_dispatch_only:
        item = pending_queue_item(queue, fix_excluded_routing_keys, kinds={"legacy_finding_fix", APPROVAL_PACKAGE_WORKORDER_KIND})
        if item:
            return item, "dispatch_pending", ["Dispatched one pending autonomous fix queue item."], False

    if not read_only_dispatch_only and fix_dispatches < max_fix_dispatches:
        fix_candidates = next_fix_candidate_group(queue, fix_excluded_routing_keys)
        if fix_candidates:
            item = queue_item_from_fix_candidates(fix_candidates)
            source_ids = ", ".join(str(candidate["id"]) for candidate in fix_candidates)
            return item, "queue_and_dispatch_fix", [f"Queued autonomous fix workorder from reviewed finding(s): {source_ids}."], True

    if discovery_dispatches < max_discovery_dispatches:
        discovery_item = next_planned_discovery_candidate(planned_discovery_items, read_excluded_routing_keys)
        if discovery_item:
            planner = discovery_item.get("discovery_planner") if isinstance(discovery_item.get("discovery_planner"), dict) else {}
            reason = str(planner.get("reason_ja") or "AI discovery planner が優先した read-only 新規探索です。")
            return discovery_item, "queue_and_dispatch_discovery", [reason], True

    investigation_kinds = {"legacy_finding_import", "discovery_scan"} if read_only_dispatch_only else {"legacy_finding_import", DECISION_WORKORDER_KIND, "discovery_scan"}
    item = pending_queue_item(queue, read_excluded_routing_keys, kinds=investigation_kinds)
    if item:
        return item, "dispatch_pending", ["Dispatched one pending investigation queue item."], False

    proposal = next_dispatchable_proposal(queue, read_excluded_routing_keys)
    if proposal:
        item = queue_item_from_proposal(proposal)
        return item, "queue_and_dispatch", ["Queued one dispatchable legacy finding proposal."], True

    if not read_only_dispatch_only and decision_dispatches < max_decision_dispatches:
        decision_proposal = next_decision_proposal(queue, read_excluded_routing_keys)
        if decision_proposal:
            item = queue_item_from_decision_proposal(decision_proposal)
            return item, "queue_and_dispatch_decision", ["Queued one approval-gated finding as a visible decision worker."], True

    discovery_item = next_planned_discovery_candidate(planned_discovery_items, read_excluded_routing_keys)
    if discovery_item:
        planner = discovery_item.get("discovery_planner") if isinstance(discovery_item.get("discovery_planner"), dict) else {}
        reason = str(planner.get("reason_ja") or "AI discovery planner が優先した read-only 新規探索です。")
        return discovery_item, "queue_and_dispatch_discovery", [reason], True

    return None, "approval_needed" if approval_needed_count(queue) else "no_op", [], False


def effective_max_fix_dispatches(args: argparse.Namespace) -> int:
    """Return the effective autonomous fix dispatch cap for this run."""

    configured = getattr(args, "max_fix_dispatches", None)
    if configured is None:
        return int(args.max_worker_dispatches)
    return int(configured)


def effective_max_decision_dispatches(args: argparse.Namespace) -> int:
    """Return the effective decision-thread dispatch cap for this run."""

    return int(getattr(args, "max_decision_dispatches", DEFAULT_MAX_DECISION_DISPATCHES))


def effective_max_discovery_dispatches(args: argparse.Namespace) -> int:
    """Return the effective new-discovery dispatch cap for this run."""

    return int(getattr(args, "max_discovery_dispatches", DEFAULT_MAX_DISCOVERY_DISPATCHES))


def dispatch_worker_batch(args: argparse.Namespace) -> dict[str, Any]:
    """Dispatch multiple independent worker items without waiting for completion."""

    queue = read_queue()
    workers = load_workers()
    edit_excluded_routing_keys = edit_unavailable_worker_routing_keys(workers)
    fix_excluded_routing_keys = fix_unavailable_worker_routing_keys(workers)
    read_excluded_routing_keys = read_unavailable_worker_routing_keys(workers)
    dispatched: list[dict[str, Any]] = []
    decision_dispatches = 0
    discovery_dispatches = 0
    fix_dispatches = 0
    max_decision_dispatches = effective_max_decision_dispatches(args)
    max_discovery_dispatches = effective_max_discovery_dispatches(args)
    max_fix_dispatches = effective_max_fix_dispatches(args)
    read_only_dispatch_only = bool(getattr(args, "_read_only_dispatch_only", False))
    local_queue = [dict(item) for item in queue]
    discovery_plan = plan_discovery_batch(
        local_queue,
        read_excluded_routing_keys,
        max_dispatches=max_discovery_dispatches,
        use_llm=not bool(getattr(args, "disable_discovery_planner", False)),
    )
    planned_discovery_items = list(discovery_plan.get("items") or [])
    for _ in range(args.max_worker_dispatches):
        item, action, notes, should_append = next_worker_batch_item(
            local_queue if args.dry_run else read_queue(),
            discovery_dispatches=discovery_dispatches,
            planned_discovery_items=planned_discovery_items,
            edit_excluded_routing_keys=edit_excluded_routing_keys,
            fix_excluded_routing_keys=fix_excluded_routing_keys,
            read_excluded_routing_keys=read_excluded_routing_keys,
            decision_dispatches=decision_dispatches,
            fix_dispatches=fix_dispatches,
            max_decision_dispatches=max_decision_dispatches,
            max_discovery_dispatches=max_discovery_dispatches,
            max_fix_dispatches=max_fix_dispatches,
            read_only_dispatch_only=read_only_dispatch_only,
        )
        if not item:
            break
        item = enrich_item_worker_routing(item)
        routing_key = item_routing_key(item)
        if should_append:
            local_queue.append(item)
            if not args.dry_run:
                current_queue = read_queue()
                current_queue.append(item)
                write_queue(current_queue)
        result = dispatch_queue_item(item, args, action=action, notes=notes)
        dispatched.append(result)
        edit_excluded_routing_keys.add(routing_key)
        fix_excluded_routing_keys.add(routing_key)
        read_excluded_routing_keys.add(routing_key)
        if item.get("kind") == "legacy_finding_fix":
            fix_dispatches += 1
        if item.get("kind") == "discovery_scan" and action == "queue_and_dispatch_discovery":
            discovery_dispatches += 1
        if item.get("kind") == DECISION_WORKORDER_KIND:
            decision_dispatches += 1
    if dispatched:
        return {
            "ok": True,
            "mutated": not args.dry_run,
            "action": "dispatch_batch",
            "dispatch_count": len(dispatched),
            "dispatches": dispatched,
            "discovery_plan": {
                "candidate_count": discovery_plan.get("candidate_count", 0),
                "fallback_ids": discovery_plan.get("fallback_ids", []),
                "planner": discovery_plan.get("planner", {}),
                "selected_ids": [item.get("id") for item in planned_discovery_items],
            },
        }

    action = "approval_needed" if approval_needed_count(queue) else "no_op"
    report = None
    notification = None
    if not args.dry_run:
        note = (
            f"No dispatchable legacy finding proposals remain; {approval_needed_count(queue)} approval-needed findings still lack decision worker threads."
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


def product_sync_command(args: argparse.Namespace) -> dict[str, Any]:
    """Run only the product worktree sync gate."""

    source_branch = release_config(args.deploy_env)["source_branch"]
    status = product_worktree_status(source_branch)
    action = product_sync_action(status) or "product_worktree_current"
    item = product_sync_item(status, action)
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
        notes = ["Automation product worktree refs are already current."]
        if status.get("release_lane_can_continue"):
            notes.append("Review-gated dirty leftovers remain visible but do not block ref-based staging release evaluation.")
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

    if action == "product_worktree_merge_resolution":
        record_product_worktree_sync(action, status)
        return queue_or_dispatch_merge_resolution(status, args)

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

    if action == "product_worktree_integrate":
        try:
            integration_payload = execute_product_worktree_integration(status)
        except SystemExit as exc:
            record_product_worktree_sync("product_worktree_integrate_needs_merge_resolution", status, {"blockers": [str(exc)]})
            return queue_or_dispatch_merge_resolution(status, args, extra_blockers=[str(exc)])
        item["status"] = "integrated"
        item["source_head"] = integration_payload["after_source_head"]
        item["product_head"] = integration_payload["after_product_head"]
        report = write_product_integration_report(action, item, integration_payload)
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
            "integration": integration_payload,
            "notification": notification,
            "product_worktree": integration_payload["after"],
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


def auto_commit_command(args: argparse.Namespace) -> dict[str, Any]:
    """Run only the canonical checkout auto-commit lane."""

    status = auto_commit_status()
    item = {
        "id": f"canonical-auto-commit-{compact_digest(json.dumps(status.get('dirty_files', []), ensure_ascii=False, sort_keys=True))}",
        "kind": "canonical_auto_commit",
        "status": "pending" if status.get("committable") else "current",
        "display_name": display_name_for_owner("control-plane", "canonical checkout auto-commit"),
        "owner_area": "control-plane",
        "title": "Auto-commit canonical checkout changes",
        "commit_count": 0,
        "blocked_count": len(status.get("blocked_entries") or []),
    }
    if args.dry_run or not status.get("committable"):
        return {
            "ok": True,
            "mutated": False,
            "action": "canonical_auto_commit" if status.get("committable") else "canonical_auto_commit_current",
            "auto_commit": status,
            "selected_item": item,
        }
    auto_report = report_path("canonical-auto-commit.md")
    result = execute_auto_commit(status, workspace_relative(auto_report))
    skipped_count = len(result.get("skipped_groups") or [])
    item["status"] = "committed" if result["commits"] and not skipped_count else "partial" if result["commits"] else "blocked"
    item["commits"] = result["commits"]
    item["commit_count"] = len(result["commits"])
    item["blocked_count"] = len(status.get("blocked_entries") or []) + skipped_count
    item["skipped_count"] = skipped_count
    record_auto_commit("canonical_auto_commit", status, result)
    write_auto_commit_report(auto_report, status, result)
    notification = notify_gmail(
        action="canonical_auto_commit",
        item=item,
        dispatch_result=None,
        report=auto_report,
        send=args.send_gmail,
        force=args.force_notify,
        to_address=args.to,
    )
    return {
        "ok": True,
        "mutated": bool(result["commits"]),
        "action": "canonical_auto_commit",
        "auto_commit": result,
        "notification": notification,
        "report_path": workspace_relative(auto_report),
        "selected_item": item,
    }


def product_auto_commit_command(args: argparse.Namespace) -> dict[str, Any]:
    """Run only the automation product worktree auto-commit lane."""

    status = product_worktree_auto_commit_status()
    item = {
        "id": f"product-worktree-auto-commit-{compact_digest(json.dumps(status.get('dirty_files', []), ensure_ascii=False, sort_keys=True))}",
        "kind": "product_worktree_auto_commit",
        "status": "pending" if status.get("committable") else "current",
        "display_name": display_name_for_owner("control-plane", "automation worktree auto-commit"),
        "owner_area": "control-plane",
        "title": "Auto-commit automation product worktree changes",
        "commit_count": 0,
        "blocked_count": len(status.get("blocked_entries") or []),
    }
    if args.dry_run or not status.get("committable"):
        return {
            "ok": True,
            "mutated": False,
            "action": "product_worktree_auto_commit" if status.get("committable") else "product_worktree_auto_commit_current",
            "auto_commit": status,
            "selected_item": item,
        }
    auto_report = report_path("product-worktree-auto-commit.md")
    result = execute_product_worktree_auto_commit(status, workspace_relative(auto_report))
    skipped_count = len(result.get("skipped_groups") or [])
    item["status"] = "committed" if result["commits"] and not skipped_count else "partial" if result["commits"] else "blocked"
    item["commits"] = result["commits"]
    item["commit_count"] = len(result["commits"])
    item["blocked_count"] = len(status.get("blocked_entries") or []) + skipped_count
    item["skipped_count"] = skipped_count
    record_product_worktree_auto_commit("product_worktree_auto_commit", status, result)
    write_auto_commit_report(auto_report, status, result)
    notification = notify_gmail(
        action="product_worktree_auto_commit",
        item=item,
        dispatch_result=None,
        report=auto_report,
        send=args.send_gmail,
        force=args.force_notify,
        to_address=args.to,
    )
    return {
        "ok": True,
        "mutated": bool(result["commits"]),
        "action": "product_worktree_auto_commit",
        "auto_commit": result,
        "notification": notification,
        "report_path": workspace_relative(auto_report),
        "selected_item": item,
    }


def validate_flag_combination(args: argparse.Namespace) -> None:
    """Fail fast for unsupported CLI flag combinations."""

    if args.command not in {"auto-commit", "legacy-import", "product-auto-commit", "product-sync", "release-status", "retention", "run-once", "worker-cleanup", "worker-dispatch", "worker-sync"} and args.dry_run:
        raise SystemExit("--dry-run is only valid with auto-commit, legacy-import, product-auto-commit, product-sync, release-status, retention, run-once, worker-cleanup, worker-dispatch, or worker-sync")
    if args.command != "legacy-import" and args.compact:
        raise SystemExit("--compact is only valid with legacy-import --dry-run")
    if args.command not in {"digest", "run-once"} and args.operator_json:
        raise SystemExit("--operator-json is only valid with digest or run-once")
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
    if args.command == "worker-runner" and not args.run_file:
        raise SystemExit("worker-runner requires --run-file")
    if args.command == "worker-retire" and not args.session_id:
        raise SystemExit("worker-retire requires --session-id")
    if args.allow_staging_deploy and args.deploy_env != "staging":
        raise SystemExit("--allow-staging-deploy is only valid with --deploy-env staging")
    if args.max_worker_dispatches < 1:
        raise SystemExit("--max-worker-dispatches must be at least 1")
    if args.max_decision_dispatches < 0:
        raise SystemExit("--max-decision-dispatches must be at least 0")
    if args.max_discovery_dispatches < 0:
        raise SystemExit("--max-discovery-dispatches must be at least 0")
    if args.max_fix_dispatches is not None and args.max_fix_dispatches < 0:
        raise SystemExit("--max-fix-dispatches must be at least 0")
    if args.max_worker_archives < 0:
        raise SystemExit("--max-worker-archives must be at least 0")
    if args.max_semantic_worker_cleanup < 0:
        raise SystemExit("--max-semantic-worker-cleanup must be at least 0")
    if args.max_result_update_requests < 0:
        raise SystemExit("--max-result-update-requests must be at least 0")


def worker_list() -> dict[str, Any]:
    """Return worker registry contents."""

    refresh_payload = refresh_worker_runs()
    workers = refresh_payload["workers"]
    waiting_reconciled = reconcile_worker_waiting_state(read_queue(), workers)
    if waiting_reconciled:
        write_json(WORKERS_PATH, workers)
    worker_truth = worker_runtime_truth_summary(workers)
    return {
        "ok": True,
        "refresh": {"mutated": refresh_payload["mutated"] or waiting_reconciled, "refreshed": refresh_payload["refreshed"]},
        "workers": workers["workers"],
        "worker_count": len(workers["workers"]),
        "active_workers": worker_truth["running_worker_processes"],
        "active_worker_threads": worker_truth["reusable_worker_threads"],
        "reusable_worker_threads": worker_truth["reusable_worker_threads"],
        "running_worker_processes": worker_truth["running_worker_processes"],
        "running_workers": worker_truth["running_worker_processes"],
        "stale_running_workers": worker_truth["stale_running_workers"],
        "waiting_workers": worker_truth["waiting_workers"],
    }


def worker_dispatch(args: argparse.Namespace) -> dict[str, Any]:
    """Dispatch a worker turn through the interactive Codex CLI."""

    refresh_payload = {"workers": load_workers()} if args.dry_run else refresh_worker_runs()
    workers = refresh_payload["workers"]
    owner_area = normalized_owner_area(args.owner_area.strip())
    requested_lane = str(getattr(args, "worker_lane", "") or "").strip()
    lane = select_worker_lane(owner_area, {"worker_lane": requested_lane} if requested_lane else {})
    worker_lane = str(lane["id"])
    requested_conflict_key = str(getattr(args, "conflict_key", "") or "").strip()
    conflict_key = str(lane.get("conflict_key") or worker_lane)
    if requested_conflict_key and requested_conflict_key != conflict_key:
        raise SystemExit(f"conflict key `{requested_conflict_key}` does not match worker lane `{worker_lane}`")
    requested_session_id = str(getattr(args, "session_id", "") or "").strip()
    if requested_session_id:
        existing_worker = find_worker_by_session(workers, requested_session_id)
        if not existing_worker:
            raise SystemExit(f"worker session `{requested_session_id}` is not registered")
    else:
        existing_worker = None if args.no_reuse else find_active_worker(workers, owner_area, conflict_key=conflict_key)
    resume_session_id = worker_session_id(existing_worker) if existing_worker else ""
    workorder_id = args.workorder_id or f"manual-{worker_lane}-{dt.datetime.now().strftime('%Y%m%d%H%M%S')}"
    done_token = f"{WORKER_DONE_PREFIX}{workorder_id}"
    requested_display_name = str(args.display_name or "").strip()
    display_name = requested_display_name or (existing_worker.get("display_name") if existing_worker else "") or display_name_for_owner(worker_lane)
    allow_staging_release = bool(
        getattr(args, "allow_staging_release", False)
        or (owner_area == RELEASE_OWNER_AREA and getattr(args, "allow_staging_deploy", False))
    )
    allow_product_commit = bool(getattr(args, "allow_product_commit", False))
    allow_merge_resolution = bool(getattr(args, "allow_merge_resolution", False))
    network_required = worker_network_preflight_required(owner_area, worker_lane, allow_staging_release)
    extra_writable_roots = worker_extra_writable_roots(allow_staging_release=allow_staging_release)
    prompt = build_worker_prompt(
        args.prompt,
        done_token,
        display_name=display_name,
        allow_staging_release=allow_staging_release,
        allow_product_commit=allow_product_commit,
        allow_merge_resolution=allow_merge_resolution,
    )
    argv = build_codex_argv(
        resume_session_id=resume_session_id or None,
        sandbox=args.sandbox,
        approval_policy=args.approval_policy,
        extra_writable_roots=extra_writable_roots,
        network_access_required=network_required,
    )
    mode = "resume" if existing_worker else "new"
    prompt_digest = compact_digest(prompt)
    run_id = f"{dt.datetime.now().strftime('%Y%m%d%H%M%S')}-{compact_digest(workorder_id + prompt_digest)}"
    dispatch = {
        "mode": mode,
        "owner_area": owner_area,
        "worker_lane": worker_lane,
        "conflict_key": conflict_key,
        "display_name": display_name,
        "workorder_id": workorder_id,
        "done_token": done_token,
        "prompt_sha256_16": prompt_digest,
        "command": redacted_command_display(argv, prompt_digest),
        "cwd": str(WORKSPACE_ROOT.relative_to(WORKSPACE_ROOT) or "."),
        "codex_cd": codex_cd_arg(),
        "dry_run": args.dry_run,
        "extra_writable_roots": [str(path) for path in extra_writable_roots],
        "allow_staging_release": allow_staging_release,
        "allow_product_commit": allow_product_commit,
        "allow_merge_resolution": allow_merge_resolution,
        "runner_run_id": run_id,
    }
    network_preflight = (
        {
            "checked_at": now_iso(),
            "required": network_required,
            "skipped": True,
            "reason": "dry_run",
            "ok": True,
        }
        if args.dry_run
        else worker_host_network_preflight(
            sandbox=args.sandbox,
            owner_area=owner_area,
            worker_lane=worker_lane,
            allow_staging_release=allow_staging_release,
            network_access_override=network_required and args.sandbox == "workspace-write",
        )
    )
    dispatch["network_preflight"] = network_preflight
    if args.dry_run:
        return {"ok": True, "mutated": False, "dispatch": dispatch}
    if network_preflight.get("required") and not network_preflight.get("ok"):
        return {
            "ok": False,
            "mutated": False,
            "dispatch": dispatch,
            "display_name": display_name,
            "session_id": resume_session_id,
            "reused_existing_worker": existing_worker is not None,
            "runner_status": WORKER_NETWORK_PREFLIGHT_FAILED,
            "worker_start_state": WORKER_NETWORK_PREFLIGHT_FAILED,
        }

    timestamp = now_iso()
    wait_for_worker = bool(getattr(args, "wait_workers", False))
    if wait_for_worker:
        result = run_interactive_codex(
            argv,
            prompt=prompt,
            done_token=done_token,
            resume_session_id=resume_session_id,
            timeout_seconds=args.timeout_seconds,
        )
        thread_registration = register_codex_thread_title(result["session_id"], display_name)
        dispatch.update(
            {
                "dry_run": False,
                "session_id": result["session_id"],
                "duration_seconds": result["duration_seconds"],
                "output_bytes": result["output_bytes"],
                "dispatched_at": timestamp,
                "runner_status": "completed",
                "worker_start_state": WORKER_START_COMPLETED,
                "thread_registration": thread_registration,
            }
        )
        session_id = result["session_id"]
    else:
        runner = start_detached_worker_runner(
            {
                "allow_product_commit": allow_product_commit,
                "allow_merge_resolution": allow_merge_resolution,
                "allow_staging_release": allow_staging_release,
                "argv": argv,
                "display_name": display_name,
                "done_token": done_token,
                "extra_writable_roots": [str(path) for path in extra_writable_roots],
                "owner_area": owner_area,
                "worker_lane": worker_lane,
                "conflict_key": conflict_key,
                "prompt": prompt,
                "prompt_sha256_16": prompt_digest,
                "resume_session_id": resume_session_id,
                "run_id": run_id,
                "timeout_seconds": args.timeout_seconds,
                "workorder_id": workorder_id,
            }
        )
        dispatch.update(
            {
                "detached": True,
                "dispatched_at": timestamp,
                "dry_run": False,
                "session_id": resume_session_id,
                "worker_start_state": WORKER_START_THREAD_KNOWN if resume_session_id else WORKER_START_UNTRACKED,
                **runner,
            }
        )
        session_id = resume_session_id
        thread_registration = None
    if existing_worker:
        clear_worker_waiting_state(existing_worker)
        existing_worker["display_name"] = display_name
        existing_worker["worker_lane"] = worker_lane
        existing_worker["conflict_key"] = conflict_key
        existing_worker["last_dispatch_at"] = timestamp
        existing_worker["last_workorder_id"] = workorder_id
        existing_worker["status"] = "active" if wait_for_worker else "running"
        if not wait_for_worker:
            existing_worker["current_run_id"] = run_id
            existing_worker["current_workorder_id"] = workorder_id
            existing_worker["runner_pid"] = dispatch.get("runner_pid")
        if session_id:
            existing_worker["session_id"] = session_id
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
                "worker_lane": worker_lane,
                "conflict_key": conflict_key,
                "session_id": session_id,
                "source": "cli",
                "status": "active" if wait_for_worker else "running",
                **(
                    {}
                    if wait_for_worker
                    else {
                        "current_run_id": run_id,
                        "current_workorder_id": workorder_id,
                        "runner_pid": dispatch.get("runner_pid"),
                    }
                ),
                "worker_kind": "interactive_cli",
            }
        )
    write_json(WORKERS_PATH, workers)
    payload = {
        "ok": True,
        "mutated": True,
        "dispatch": dispatch,
        "display_name": display_name,
        "session_id": session_id,
        "reused_existing_worker": existing_worker is not None,
        "runner_status": dispatch.get("runner_status", "completed"),
        "worker_start_state": dispatch.get("worker_start_state", ""),
    }
    if thread_registration:
        payload["thread_registration"] = thread_registration
    return payload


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


def worker_cleanup_command(args: argparse.Namespace) -> dict[str, Any]:
    """Inspect or apply worker lifecycle cleanup and Codex App archival."""

    apply_cleanup = bool(getattr(args, "apply_worker_cleanup", False)) and not args.dry_run
    refresh_payload = refresh_worker_runs() if apply_cleanup else {"mutated": False, "refreshed": [], "workers": load_workers()}
    queue = read_queue()
    queue_changed = sync_queue_worker_run_state(queue, refresh_payload["workers"])
    stale_decision_payload = (
        reconcile_stale_decision_queue_items(queue)
        if apply_cleanup
        else {"mutated": False, "changed": [], "changed_count": 0}
    )
    queue_changed = stale_decision_payload["mutated"] or queue_changed
    workers_changed = reconcile_worker_waiting_state(queue, refresh_payload["workers"]) if apply_cleanup else False
    if queue_changed and apply_cleanup:
        write_queue(queue)
    if workers_changed and apply_cleanup:
        write_json(WORKERS_PATH, refresh_payload["workers"])
    cleanup_args = argparse.Namespace(**vars(args))
    cleanup_args.apply_worker_cleanup = apply_cleanup
    cleanup_args.dry_run = not apply_cleanup
    payload = worker_cleanup_payload(cleanup_args, write_report=apply_cleanup)
    payload["refresh"] = {"mutated": refresh_payload["mutated"], "refreshed": refresh_payload.get("refreshed", [])}
    payload["queue_synced_from_worker_runs"] = bool(queue_changed and apply_cleanup)
    payload["stale_decisions"] = stale_decision_payload
    return payload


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
    lane_errors = validate_worker_lane_catalog()
    if lane_errors:
        raise SystemExit("; ".join(lane_errors))
    pending = [item for item in queue if item.get("status") == "pending"]
    worker_truth = worker_runtime_truth_summary(workers)
    release_payload = release_status("staging") if CANONICAL_PRODUCT_ROOT.exists() else {}
    product_sync_payload = product_worktree_status("develop") if CANONICAL_PRODUCT_ROOT.exists() and PRODUCT_ROOT.exists() else {}
    auto_commit_payload = auto_commit_status() if CANONICAL_PRODUCT_ROOT.exists() else {}
    product_auto_commit_payload = product_worktree_auto_commit_status() if PRODUCT_ROOT.exists() else {}
    digest = build_control_plane_digest() if not missing else {"counts": {}}
    product_metadata_blocker = ""
    if isinstance(product_sync_payload, dict):
        product_metadata_blocker = product_git_metadata_blocker(product_sync_payload.get("product_git_metadata", {}))
    return {
        "ok": not missing and not product_metadata_blocker,
        "control_root": str(CONTROL_ROOT),
        "product_root": str(PRODUCT_ROOT),
        "canonical_product_root": str(CANONICAL_PRODUCT_ROOT),
        "missing": missing,
        "product_git_metadata_blocker": product_metadata_blocker,
        "state_status": state.get("status"),
        "legacy_policy": state.get("legacy_policy"),
        "queue_items": len(queue),
        "pending_items": len(pending),
        "worker_lanes": len(WORKER_LANES),
        "workers": len(workers.get("workers", [])),
        "active_workers": worker_truth["running_worker_processes"],
        "active_worker_threads": worker_truth["reusable_worker_threads"],
        "reusable_worker_threads": worker_truth["reusable_worker_threads"],
        "running_worker_processes": worker_truth["running_worker_processes"],
        "stale_running_workers": worker_truth["stale_running_workers"],
        "waiting_workers": worker_truth["waiting_workers"],
        "product_worktree": product_sync_payload,
        "auto_commit": auto_commit_payload,
        "product_worktree_auto_commit": product_auto_commit_payload,
        "release": release_payload,
        "digest_counts": digest.get("counts", {}),
    }


def digest_command() -> dict[str, Any]:
    """Return the current human-oriented control-plane digest."""

    refresh = final_worker_refresh()
    digest = build_control_plane_digest()
    return {
        "ok": True,
        "mutated": bool(refresh.get("mutated")),
        "refresh": refresh,
        "digest": digest,
        "digest_text": control_plane_digest_text(digest=digest),
    }


def path_age_days(path: Path) -> float:
    """Return file age in local days."""

    return max(0.0, (time.time() - path.stat().st_mtime) / 86400)


def retention_candidate(path: Path, *, kind: str, keep_days: int, reason: str) -> dict[str, Any] | None:
    """Return a retention candidate when a file is older than its keep window."""

    if not path.is_file():
        return None
    age_days = path_age_days(path)
    if age_days < keep_days:
        return None
    return {
        "age_days": round(age_days, 2),
        "kind": kind,
        "keep_days": keep_days,
        "path": workspace_relative(path),
        "reason": reason,
    }


def retention_candidates() -> list[dict[str, Any]]:
    """Return non-destructive archive candidates for generated runtime artifacts."""

    candidates: list[dict[str, Any]] = []
    if RUNTIME_REPORTS_ENABLED:
        for path in sorted(REPORTS_ROOT.rglob("*.md")):
            candidate = retention_candidate(
                path,
                kind="report",
                keep_days=RETENTION_REPORT_KEEP_DAYS,
                reason="old control-plane report; keep recent reports in place and archive historical noise",
            )
            if candidate:
                candidates.append(candidate)
    for path in sorted(WORKER_RUNS_ROOT.glob("*")):
        candidate = retention_candidate(
            path,
            kind="worker_run",
            keep_days=RETENTION_WORKER_RUN_KEEP_DAYS,
            reason="old detached worker runner metadata/log/result file",
        )
        if candidate:
            candidates.append(candidate)
    return candidates


def write_retention_report(candidates: list[dict[str, Any]], archived: list[dict[str, Any]], *, applied: bool) -> Path:
    """Write a report for runtime retention inspection or archive application."""

    if not RUNTIME_REPORTS_ENABLED:
        return runtime_report_reference_path()
    path = report_path("runtime-retention.md")
    lines = [
        "# Runtime Retention",
        "",
        f"Date: {now_iso()}",
        f"Applied: {applied}",
        "",
        "## Summary",
        "",
        f"- candidates: {len(candidates)}",
        f"- archived: {len(archived)}",
        f"- archive_root: {workspace_relative(RETENTION_ARCHIVE_ROOT)}",
        "",
        "## Candidates",
        "",
    ]
    if candidates:
        for item in candidates:
            lines.append(f"- {item['path']} ({item['kind']}, age {item['age_days']}d, keep {item['keep_days']}d): {item['reason']}")
    else:
        lines.append("- none")
    lines.extend(["", "## Archived", ""])
    if archived:
        for item in archived:
            lines.append(f"- {item['source']} -> {item['destination']}")
    else:
        lines.append("- none")
    write_text(path, "\n".join(lines) + "\n")
    return path


def archive_retention_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Move retention candidates into the codex-automation archive tree."""

    batch_root = RETENTION_ARCHIVE_ROOT / dt.datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    archived: list[dict[str, Any]] = []
    for item in candidates:
        source = WORKSPACE_ROOT / str(item["path"])
        if not source.exists():
            continue
        try:
            relative = source.relative_to(AUTOMATION_ROOT)
        except ValueError:
            relative = Path(source.name)
        destination = batch_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        archived.append(
            {
                "source": workspace_relative(source),
                "destination": workspace_relative(destination),
                "kind": item["kind"],
            }
        )
    return archived


def retention_command(args: argparse.Namespace) -> dict[str, Any]:
    """Inspect or archive old generated control-plane artifacts."""

    candidates = retention_candidates()
    apply_retention = bool(getattr(args, "apply_retention", False)) and not args.dry_run
    archived = archive_retention_candidates(candidates) if apply_retention and candidates else []
    report = write_retention_report(candidates, archived, applied=apply_retention) if apply_retention else None
    return {
        "ok": True,
        "mutated": bool(archived),
        "action": "retention_archive" if archived else "retention_status",
        "archive_root": workspace_relative(RETENTION_ARCHIVE_ROOT),
        "archived": archived,
        "candidate_count": len(candidates),
        "candidates": candidates,
        "dry_run": args.dry_run or not bool(getattr(args, "apply_retention", False)),
        "report_path": workspace_relative(report) if report else None,
    }


def main() -> int:
    """Run the CLI."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "validate", "auto-commit", "digest", "legacy-import", "product-auto-commit", "product-sync", "release-status", "retention", "run-once", "worker-cleanup", "worker-dispatch", "worker-list", "worker-retire", "worker-runner", "worker-sync"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--operator-json", action="store_true")
    parser.add_argument("--progress-jsonl", action="store_true")
    parser.add_argument("--owner-area")
    parser.add_argument("--worker-lane")
    parser.add_argument("--conflict-key")
    parser.add_argument("--prompt")
    parser.add_argument("--workorder-id")
    parser.add_argument("--run-file")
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
    parser.add_argument("--disable-auto-commit", action="store_true")
    parser.add_argument("--allow-product-commit", action="store_true")
    parser.add_argument("--wait-workers", action="store_true")
    parser.add_argument("--max-worker-dispatches", type=int, default=DEFAULT_MAX_WORKER_DISPATCHES)
    parser.add_argument("--max-decision-dispatches", type=int, default=DEFAULT_MAX_DECISION_DISPATCHES)
    parser.add_argument("--max-discovery-dispatches", type=int, default=DEFAULT_MAX_DISCOVERY_DISPATCHES)
    parser.add_argument("--max-fix-dispatches", type=int, default=None)
    parser.add_argument("--max-management-actions", type=int, default=DEFAULT_MAX_MANAGEMENT_ACTIONS)
    parser.add_argument("--max-worker-archives", type=int, default=MAX_WORKER_ARCHIVES_PER_RUN)
    parser.add_argument("--max-semantic-worker-cleanup", type=int, default=SEMANTIC_WORKER_CLEANUP_MAX_WORKERS)
    parser.add_argument("--max-result-update-requests", type=int, default=MAX_RESULT_UPDATE_REQUESTS_PER_RUN)
    parser.add_argument("--apply-retention", action="store_true")
    parser.add_argument("--apply-worker-cleanup", action="store_true")
    parser.add_argument("--disable-worker-cleanup", action="store_true")
    parser.add_argument("--disable-semantic-worker-cleanup", action="store_true")
    parser.add_argument("--disable-discovery-planner", action="store_true")
    args = parser.parse_args()
    validate_flag_combination(args)
    if args.command == "auto-commit":
        payload = auto_commit_command(args)
    elif args.command == "digest":
        payload = digest_command()
    elif args.command == "legacy-import":
        payload = legacy_import_dry_run(compact=args.compact)
    elif args.command == "product-auto-commit":
        payload = product_auto_commit_command(args)
    elif args.command == "product-sync":
        payload = product_sync_command(args)
    elif args.command == "release-status":
        payload = release_status(args.deploy_env)
        payload["mutated"] = False
    elif args.command == "retention":
        payload = retention_command(args)
    elif args.command == "run-once":
        payload = control_run_once(args)
    elif args.command == "worker-cleanup":
        payload = worker_cleanup_command(args)
    elif args.command == "worker-dispatch":
        payload = worker_dispatch(args)
    elif args.command == "worker-list":
        payload = worker_list()
    elif args.command == "worker-retire":
        payload = worker_retire(args)
    elif args.command == "worker-runner":
        payload = worker_runner(args)
    elif args.command == "worker-sync":
        payload = worker_sync(args)
    else:
        payload = validate()
    if args.command in {"digest", "run-once"}:
        payload = attach_operator_view(payload, command=args.command)
    if args.operator_json:
        payload = operator_json_payload(payload)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
