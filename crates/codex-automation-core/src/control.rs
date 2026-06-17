use crate::app_dirs::{display_path, ensure_app_dirs};
use crate::storage::{
    ensure_target_exists, now_iso, submit_result, workorder_status_for_result, write_event,
};
use crate::workspace;
use anyhow::{bail, Context, Result};
use chrono::{DateTime, Utc};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

#[derive(Debug, Default)]
struct PromptCustomInstructions {
    control_plane: String,
    target: String,
    worker: String,
}

const STALE_HANDOFF_READY_SECONDS: i64 = 10 * 60;

#[derive(Debug, Clone)]
struct DiscoveryScopeState {
    status: String,
    last_scan_head: Option<String>,
    suggested_action: Option<String>,
}

#[derive(Debug, Default)]
struct DiscoveryScopeSelection {
    scopes: Vec<String>,
    skipped_scopes: Vec<Value>,
    current_head: Option<String>,
}

fn required(value: &str, name: &str) -> Result<String> {
    let trimmed = value.trim();
    if trimmed.is_empty() {
        bail!("{name} is required");
    }
    Ok(trimmed.to_owned())
}

fn ensure_workorder_exists(conn: &Connection, target_id: &str, workorder_id: &str) -> Result<()> {
    let exists: Option<String> = conn
        .query_row(
            "SELECT id FROM workorders WHERE target_id = ?1 AND id = ?2",
            params![target_id, workorder_id],
            |row| row.get(0),
        )
        .optional()?;
    if exists.is_none() {
        bail!("workorder is not registered: {workorder_id}");
    }
    Ok(())
}

fn path_segment(value: &str, name: &str) -> Result<String> {
    let trimmed = required(value, name)?;
    if trimmed == "." || trimmed == ".." || trimmed.contains('/') || trimmed.contains('\\') {
        bail!("{name} must be a plain id without path separators");
    }
    Ok(trimmed)
}

fn required_field<'a>(payload: &'a Value, key: &str) -> Result<&'a Value> {
    payload
        .get(key)
        .with_context(|| format!("worker.{key} is required"))
}

fn required_string_field(payload: &Value, key: &str) -> Result<String> {
    let value = required_field(payload, key)?
        .as_str()
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .with_context(|| format!("worker.{key} must be a non-empty string"))?;
    Ok(value.to_owned())
}

fn required_string_array(payload: &Value, key: &str) -> Result<Vec<String>> {
    let values = required_field(payload, key)?
        .as_array()
        .with_context(|| format!("worker.{key} must be an array"))?;
    let mut out = Vec::new();
    for value in values {
        let item = value
            .as_str()
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .with_context(|| format!("worker.{key} items must be non-empty strings"))?;
        out.push(item.to_owned());
    }
    if out.is_empty() {
        bail!("worker.{key} must contain at least one item");
    }
    Ok(out)
}

fn optional_string_field(payload: &Value, key: &str) -> Result<String> {
    match payload.get(key) {
        Some(value) => {
            let text = value
                .as_str()
                .with_context(|| format!("worker.{key} must be a string"))?;
            Ok(text.trim().to_owned())
        }
        None => Ok(String::new()),
    }
}

fn worker_payload(payload: &Value) -> Result<&Value> {
    let worker = payload
        .get("worker")
        .context("worker TOML must contain a [worker] table")?;
    if !worker.is_object() {
        bail!("worker TOML [worker] must be an object");
    }
    Ok(worker)
}

fn custom_instructions_from_toml(path: &Path, section: &str) -> Result<String> {
    if !path.exists() {
        return Ok(String::new());
    }
    let text = fs::read_to_string(path)
        .with_context(|| format!("failed to read {}", display_path(path)))?;
    let value: toml::Value = text
        .parse()
        .with_context(|| format!("TOML is invalid: {}", display_path(path)))?;
    let Some(section_value) = value.get(section) else {
        return Ok(String::new());
    };
    let Some(instructions_value) = section_value.get("custom_instructions") else {
        return Ok(String::new());
    };
    let instructions = instructions_value.as_str().with_context(|| {
        format!(
            "{section}.custom_instructions must be a string in {}",
            display_path(path)
        )
    })?;
    Ok(instructions.trim().to_owned())
}

fn control_workspace_path(conn: &Connection, target_id: &str) -> Result<PathBuf> {
    conn.query_row(
        "SELECT w.path
         FROM workspaces w
         INNER JOIN targets t ON t.workspace_id = w.id
         WHERE t.id = ?1",
        params![target_id],
        |row| row.get::<_, String>(0),
    )
    .map(PathBuf::from)
    .optional()?
    .with_context(|| format!("control workspace is not registered for target: {target_id}"))
}

fn prompt_custom_instructions(
    conn: &Connection,
    target_id: &str,
    worker: &Option<Value>,
) -> Result<PromptCustomInstructions> {
    let control_workspace = control_workspace_path(conn, target_id)?;
    let control_plane = custom_instructions_from_toml(
        &control_workspace.join("workers").join("control-plane.toml"),
        "worker",
    )?;
    let target = custom_instructions_from_toml(
        &control_workspace
            .join("targets")
            .join(format!("{target_id}.toml")),
        "target",
    )?;
    let worker = worker
        .as_ref()
        .and_then(|payload| payload.get("custom_instructions"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_owned();
    Ok(PromptCustomInstructions {
        control_plane,
        target,
        worker,
    })
}

fn instruction_block(label: &str, text: &str) -> String {
    if text.trim().is_empty() {
        format!("### {label}\n\nNo custom instructions configured.\n")
    } else {
        format!("### {label}\n\n{}\n", text.trim())
    }
}

fn automation_binary_path() -> String {
    env::current_exe()
        .ok()
        .map(|path| display_path(&path))
        .unwrap_or_else(|| "codex-automation".to_owned())
}

fn result_submit_prefix(target_id: &str, workorder_id: &str) -> String {
    format!(
        "{} result submit {target_id} --workorder-id {workorder_id}",
        automation_binary_path()
    )
}

fn workorder_target_pack_path(workorder: &Value) -> Option<String> {
    workorder
        .pointer("/payload/target_pack_path")
        .and_then(Value::as_str)
        .map(str::to_owned)
}

fn repository_state_block(target: &Value, workorder: &Value) -> Result<String> {
    let repo_path = value_string(target, "/repo_path", "target repo path")?;
    let worktree_path = value_string(target, "/worktree_path", "target worktree path")?;
    let shared_worktree_path = target
        .get("shared_worktree_path")
        .and_then(Value::as_str)
        .map(str::to_owned);
    let worktree_mode = if shared_worktree_path
        .as_deref()
        .is_some_and(|shared| shared != worktree_path)
    {
        "per-runner"
    } else {
        "shared-per-target"
    };
    let worktree = PathBuf::from(&worktree_path);
    let mut lines = vec![
        format!("Canonical repository: {repo_path}"),
        format!("Worker working directory ({worktree_mode}): {worktree_path}"),
    ];
    if let Some(shared_worktree_path) = shared_worktree_path {
        if shared_worktree_path != worktree_path {
            lines.push(format!("Shared target worktree: {shared_worktree_path}"));
        }
    }
    if worktree.exists() {
        lines.push("Worker worktree Git state:".to_owned());
        lines.push("```json".to_owned());
        lines.push(
            serde_json::to_string_pretty(&inspect_git_state(&worktree))
                .unwrap_or_else(|_| "{}".to_owned()),
        );
        lines.push("```".to_owned());
    } else {
        lines.push(
            "Worker worktree: not materialized yet; runner dispatch should create it before handoff."
                .to_owned(),
        );
    }
    let Some(pack_path) = workorder_target_pack_path(workorder) else {
        lines.push("Target pack: not recorded on this workorder.".to_owned());
        return Ok(lines.join("\n"));
    };
    lines.push(format!("Target pack: {pack_path}"));
    let pack = fs::read_to_string(&pack_path)
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(&text).ok());
    if let Some(git) = pack.as_ref().and_then(|value| value.pointer("/git")) {
        lines.push("Git state from target pack:".to_owned());
        lines.push("```json".to_owned());
        lines.push(serde_json::to_string_pretty(git).unwrap_or_else(|_| "{}".to_owned()));
        lines.push("```".to_owned());
    } else {
        lines.push(
            "Git state: unavailable; inspect the target checkout before assuming it is clean."
                .to_owned(),
        );
    }
    Ok(lines.join("\n"))
}

fn ensure_worker_matches_workorder(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
    worker_id: &str,
) -> Result<Value> {
    let workorder_kind: String = conn.query_row(
        "SELECT kind FROM workorders WHERE target_id = ?1 AND id = ?2",
        params![target_id, workorder_id],
        |row| row.get(0),
    )?;
    let worker = get_worker(conn, target_id, worker_id)?;
    let worker_object = worker
        .as_object()
        .context("worker payload is not an object")?;
    let allowed = worker_object
        .get("allowed_workorder_kinds")
        .and_then(Value::as_array)
        .context("worker allowed_workorder_kinds missing")?;
    let is_allowed = allowed
        .iter()
        .filter_map(Value::as_str)
        .any(|kind| kind == workorder_kind);
    if !is_allowed {
        bail!("worker {worker_id} does not allow workorder kind {workorder_kind}");
    }
    ensure_worker_dispatchable_for_kind(&worker, &workorder_kind)?;
    Ok(worker)
}

fn string_has_high_risk_term(value: &str) -> bool {
    let lower = value.to_ascii_lowercase();
    [
        "auth",
        "authentication",
        "alembic",
        "billing",
        "database",
        "deploy",
        "dependency",
        "prod",
        "production",
        "publish",
        "push",
        "payment",
        "payments",
        "release",
        "security",
        "secret",
        "secrets",
        "schema",
        "delete",
        "destroy",
        "destructive",
        "migration",
        "migrate",
    ]
    .iter()
    .any(|term| lower.contains(term))
}

fn string_is_planning_kind(value: &str) -> bool {
    let lower = value.to_ascii_lowercase();
    ["plan", "readiness", "check", "review", "diagnostic"]
        .iter()
        .any(|term| lower.contains(term))
}

fn value_contains_high_risk_term(value: &Value) -> bool {
    match value {
        Value::String(text) => string_has_high_risk_term(text),
        Value::Array(items) => items.iter().any(value_contains_high_risk_term),
        Value::Object(object) => object.iter().any(|(key, value)| {
            string_has_high_risk_term(key) && value.as_bool().unwrap_or(true)
                || value_contains_high_risk_term(value)
        }),
        _ => false,
    }
}

fn workorder_payload(workorder: &Value) -> Value {
    workorder
        .get("payload")
        .cloned()
        .unwrap_or_else(|| json!({}))
}

fn collect_high_risk_context_matches(
    value: &Value,
    pointer: &str,
    matches: &mut Vec<Value>,
    terms: &mut BTreeSet<String>,
    path_candidates: &mut BTreeSet<String>,
) {
    match value {
        Value::String(text) => {
            let trimmed = text.trim();
            if trimmed.is_empty() {
                return;
            }
            let lower = trimmed.to_ascii_lowercase();
            let mut matched_terms = Vec::new();
            for term in [
                "auth",
                "authentication",
                "alembic",
                "billing",
                "database",
                "deploy",
                "deployment",
                "dependency",
                "dependencies",
                "migration",
                "migrations",
                "payment",
                "payments",
                "production",
                "publish",
                "push",
                "release",
                "security",
                "secret",
                "secrets",
                "schema",
            ] {
                if lower.contains(term) {
                    terms.insert(term.to_owned());
                    matched_terms.push(term);
                }
            }
            if trimmed.contains('/') || trimmed.contains('\\') {
                path_candidates.insert(trimmed.replace('\\', "/"));
            }
            if !matched_terms.is_empty() && matches.len() < 32 {
                matches.push(json!({
                    "pointer": pointer,
                    "terms": matched_terms,
                    "text": trimmed.chars().take(240).collect::<String>(),
                }));
            }
        }
        Value::Array(items) => {
            for (index, item) in items.iter().enumerate() {
                collect_high_risk_context_matches(
                    item,
                    &format!("{pointer}/{index}"),
                    matches,
                    terms,
                    path_candidates,
                );
            }
        }
        Value::Object(object) => {
            for (key, item) in object {
                let child_pointer =
                    format!("{pointer}/{}", key.replace('~', "~0").replace('/', "~1"));
                if string_has_high_risk_term(key) {
                    terms.insert(key.to_ascii_lowercase());
                    if matches.len() < 32 {
                        matches.push(json!({
                            "pointer": child_pointer,
                            "terms": [key],
                            "text": format!("key:{key}"),
                        }));
                    }
                }
                collect_high_risk_context_matches(
                    item,
                    &child_pointer,
                    matches,
                    terms,
                    path_candidates,
                );
            }
        }
        _ => {}
    }
}

fn workorder_high_risk_context(conn: &Connection, target_id: &str, workorder: &Value) -> Value {
    let payload = workorder_payload(workorder);
    let mut matches = Vec::new();
    let mut terms = BTreeSet::new();
    let mut path_candidates = BTreeSet::new();
    collect_high_risk_context_matches(
        &payload,
        "/payload",
        &mut matches,
        &mut terms,
        &mut path_candidates,
    );
    let scope_risk = payload
        .pointer("/scope_definition/risk")
        .and_then(Value::as_str)
        .or_else(|| {
            payload
                .pointer("/source_result/payload/scope_definition/risk")
                .and_then(Value::as_str)
        })
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned);
    let scope_is_high = scope_risk
        .as_deref()
        .is_some_and(|risk| risk.eq_ignore_ascii_case("high"));
    if scope_is_high {
        terms.insert("scope:risk=high".to_owned());
    }
    let policy = integration_policy(conn, target_id).unwrap_or_else(|_| {
        json!({
            "high_risk_path_patterns": [
                "auth",
                "authentication",
                "billing",
                "payments",
                "security",
                "secrets",
                "deploy",
                "deployment",
                "alembic",
                "alembic/versions",
                "database",
                "db",
                "schema.sql",
                "migrations",
                "migration",
                ".env",
                "package.json",
                "Cargo.toml",
                "Cargo.lock"
            ]
        })
    });
    let path_candidates: Vec<String> = path_candidates.into_iter().collect();
    let high_risk_paths = high_risk_changed_paths(&path_candidates, &policy);
    json!({
        "has_high_risk_context": !terms.is_empty() || !high_risk_paths.is_empty() || scope_is_high,
        "scope_risk": scope_risk,
        "terms": terms.into_iter().collect::<Vec<_>>(),
        "path_candidates": path_candidates,
        "high_risk_paths": high_risk_paths,
        "matches": matches,
        "policy": {
            "source": "integration_policy.high_risk_path_patterns",
            "high_risk_path_patterns": policy.get("high_risk_path_patterns").cloned().unwrap_or_else(|| json!([])),
        }
    })
}

fn workorder_requires_approval(workorder: &Value) -> bool {
    let kind = workorder
        .get("kind")
        .and_then(Value::as_str)
        .unwrap_or_default();
    if workorder_is_security_review(kind) {
        return false;
    }
    if string_has_high_risk_term(kind) && !string_is_planning_kind(kind) {
        return true;
    }
    let payload = workorder_payload(workorder);
    value_contains_high_risk_term(payload.get("authority").unwrap_or(&Value::Null))
        || value_contains_high_risk_term(payload.get("authorities").unwrap_or(&Value::Null))
        || value_contains_high_risk_term(payload.get("grants").unwrap_or(&Value::Null))
        || value_contains_high_risk_term(payload.get("permissions").unwrap_or(&Value::Null))
}

fn approved_approval_for_workorder(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
) -> Result<Option<Value>> {
    conn.query_row(
        "SELECT id, reason, decided_by, message, updated_at
         FROM approvals
         WHERE target_id = ?1
           AND workorder_id = ?2
           AND status = 'decided'
           AND decision = 'approved'
         ORDER BY updated_at DESC, id DESC
         LIMIT 1",
        params![target_id, workorder_id],
        |row| {
            Ok(json!({
                "approval_id": row.get::<_, String>(0)?,
                "reason": row.get::<_, String>(1)?,
                "decided_by": row.get::<_, Option<String>>(2)?,
                "message": row.get::<_, Option<String>>(3)?,
                "updated_at": row.get::<_, String>(4)?,
            }))
        },
    )
    .optional()
    .context("failed to query approved approval")
}

fn approval_policy(worker: &Option<Value>) -> &str {
    worker
        .as_ref()
        .and_then(|payload| payload.get("approval_policy"))
        .and_then(Value::as_str)
        .unwrap_or("unknown")
}

fn approval_gate_for_dispatch(
    conn: &Connection,
    target_id: &str,
    workorder: &Value,
    worker: &Option<Value>,
) -> Result<Value> {
    let workorder_id = workorder
        .get("id")
        .and_then(Value::as_str)
        .context("workorder id is missing")?;
    let workorder_status = workorder
        .get("workorder_status")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let high_risk = workorder_requires_approval(workorder);
    let risk_context = workorder_high_risk_context(conn, target_id, workorder);
    let has_high_risk_context = risk_context
        .get("has_high_risk_context")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let needs_user = workorder_status == "needs_user";
    if !high_risk && !needs_user {
        return Ok(json!({
            "required": false,
            "status": if has_high_risk_context { "autonomous_high_risk_context" } else { "not_required" },
            "reason": if has_high_risk_context { "high-risk context is visible but not an explicit approval gate" } else { "workorder kind and payload do not require explicit approval" },
            "approval_policy": approval_policy(worker),
            "risk_context": risk_context,
        }));
    }
    if high_risk && worker.is_none() {
        bail!("approval-gated workorder {workorder_id} requires an explicit worker");
    }
    let policy = approval_policy(worker);
    if high_risk && policy == "never" {
        bail!("worker approval_policy=never cannot run approval-gated workorder {workorder_id}");
    }
    let approved = approved_approval_for_workorder(conn, target_id, workorder_id)?;
    let Some(approval) = approved else {
        bail!(
            "workorder {workorder_id} requires an approved approval before dispatch; run `codex-automation approval request {target_id} --workorder-id {workorder_id} --reason \"...\" --json`, then record an approved decision"
        );
    };
    Ok(json!({
        "required": true,
        "status": "approved",
        "reason": if high_risk { "high_risk_workorder" } else { "workorder_needs_user" },
        "approval_policy": policy,
        "approval": approval,
        "risk_context": risk_context,
    }))
}

fn approval_gate_preview(
    conn: &Connection,
    target_id: &str,
    workorder: &Value,
    worker: &Option<Value>,
) -> Value {
    let high_risk = workorder_requires_approval(workorder);
    let risk_context = workorder_high_risk_context(conn, target_id, workorder);
    let has_high_risk_context = risk_context
        .get("has_high_risk_context")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let workorder_status = workorder
        .get("workorder_status")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let needs_user = workorder_status == "needs_user";
    json!({
        "required": high_risk || needs_user,
        "status": if high_risk || needs_user { "approval_required_for_dispatch" } else if has_high_risk_context { "autonomous_high_risk_context" } else { "not_required" },
        "reason": if high_risk { "high_risk_workorder" } else if needs_user { "workorder_needs_user" } else if has_high_risk_context { "high-risk context is visible but not an explicit approval gate" } else { "workorder kind and payload do not require explicit approval" },
        "approval_policy": approval_policy(worker),
        "risk_context": risk_context,
    })
}

fn approval_gate_block(approval_gate: &Value) -> String {
    let required = approval_gate
        .get("required")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let pretty = serde_json::to_string_pretty(approval_gate).unwrap_or_else(|_| "{}".to_owned());
    if required {
        format!(
            "This workorder is approval-gated. Perform only the high-risk actions explicitly granted by the workorder payload and approval record.\n\n```json\n{pretty}\n```\n"
        )
    } else {
        format!(
            "No explicit approval gate is required for this handoff.\n\n```json\n{pretty}\n```\n"
        )
    }
}

fn target_payload(conn: &Connection, target_id: &str) -> Result<Value> {
    conn.query_row(
        "SELECT id, workspace_id, repo_path, worktree_path, profile, status, created_at, updated_at
         FROM targets WHERE id = ?1",
        params![target_id],
        |row| {
            Ok(json!({
                "id": row.get::<_, String>(0)?,
                "workspace_id": row.get::<_, String>(1)?,
                "repo_path": row.get::<_, String>(2)?,
                "worktree_path": row.get::<_, String>(3)?,
                "profile": row.get::<_, String>(4)?,
                "target_status": row.get::<_, String>(5)?,
                "created_at": row.get::<_, String>(6)?,
                "updated_at": row.get::<_, String>(7)?,
            }))
        },
    )
    .optional()?
    .with_context(|| format!("target is not registered: {target_id}"))
}

fn target_config_path(conn: &Connection, target_id: &str) -> Result<PathBuf> {
    let control_workspace = control_workspace_path(conn, target_id)?;
    Ok(control_workspace
        .join("targets")
        .join(format!("{target_id}.toml")))
}

fn target_scopes_path(conn: &Connection, target_id: &str) -> Result<PathBuf> {
    let control_workspace = control_workspace_path(conn, target_id)?;
    Ok(control_workspace
        .join("targets")
        .join(format!("{target_id}.scopes.toml")))
}

fn target_config(conn: &Connection, target_id: &str) -> Result<toml::Value> {
    let path = target_config_path(conn, target_id)?;
    let text = fs::read_to_string(&path)
        .with_context(|| format!("failed to read target config {}", display_path(&path)))?;
    text.parse()
        .with_context(|| format!("target config TOML is invalid: {}", display_path(&path)))
}

fn toml_bool(section: Option<&toml::Value>, key: &str, default: bool) -> bool {
    section
        .and_then(|value| value.get(key))
        .and_then(toml::Value::as_bool)
        .unwrap_or(default)
}

fn toml_string(section: Option<&toml::Value>, key: &str, default: &str) -> String {
    section
        .and_then(|value| value.get(key))
        .and_then(toml::Value::as_str)
        .unwrap_or(default)
        .trim()
        .to_owned()
}

fn toml_i64(section: Option<&toml::Value>, key: &str, default: i64) -> i64 {
    section
        .and_then(|value| value.get(key))
        .and_then(toml::Value::as_integer)
        .unwrap_or(default)
}

fn toml_required_section<'a>(
    config: &'a toml::Value,
    section_name: &str,
    config_path: &Path,
) -> Result<&'a toml::Value> {
    config.get(section_name).with_context(|| {
        format!(
            "target config {} is missing required [{section_name}] section",
            display_path(config_path)
        )
    })
}

fn toml_required_string(section: &toml::Value, section_name: &str, key: &str) -> Result<String> {
    let value = section
        .get(key)
        .and_then(toml::Value::as_str)
        .with_context(|| format!("required [{section_name}].{key} string is missing"))?
        .trim()
        .to_owned();
    if value.is_empty() {
        bail!("required [{section_name}].{key} string is empty");
    }
    Ok(value)
}

fn toml_required_bool(section: &toml::Value, section_name: &str, key: &str) -> Result<bool> {
    section
        .get(key)
        .and_then(toml::Value::as_bool)
        .with_context(|| format!("required [{section_name}].{key} boolean is missing"))
}

fn toml_required_i64(section: &toml::Value, section_name: &str, key: &str) -> Result<i64> {
    section
        .get(key)
        .and_then(toml::Value::as_integer)
        .with_context(|| format!("required [{section_name}].{key} integer is missing"))
}

fn toml_optional_bool(section: Option<&toml::Value>, key: &str, default: bool) -> Result<bool> {
    match section.and_then(|value| value.get(key)) {
        Some(value) => value
            .as_bool()
            .with_context(|| format!("optional [discovery].{key} must be a boolean")),
        None => Ok(default),
    }
}

fn toml_optional_i64(section: Option<&toml::Value>, key: &str, default: i64) -> Result<i64> {
    match section.and_then(|value| value.get(key)) {
        Some(value) => value
            .as_integer()
            .with_context(|| format!("optional [discovery].{key} must be an integer")),
        None => Ok(default),
    }
}

fn toml_string_array(section: Option<&toml::Value>, key: &str) -> Vec<String> {
    section
        .and_then(|value| value.get(key))
        .and_then(toml::Value::as_array)
        .map(|values| {
            values
                .iter()
                .filter_map(toml::Value::as_str)
                .map(str::trim)
                .filter(|value| !value.is_empty())
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default()
}

fn default_discovery_shards() -> Vec<String> {
    [
        "repository-map",
        "source-code",
        "tests-and-quality",
        "build-and-dependencies",
        "docs-and-onboarding",
        "ops-and-runtime",
    ]
    .into_iter()
    .map(str::to_owned)
    .collect()
}

fn default_security_sensitive_terms() -> Vec<String> {
    [
        "auth",
        "authentication",
        "authorization",
        "admin",
        "permission",
        "role",
        "claim",
        "access",
        "token",
        "secret",
        "credential",
        "session",
        "cookie",
        "csrf",
        "xss",
        "injection",
        "ssrf",
        "redirect",
        "webhook",
        "payment",
        "payments",
        "billing",
        "stripe",
        "deploy",
        "production",
        "runtime",
        "sandbox",
    ]
    .into_iter()
    .map(str::to_owned)
    .collect()
}

fn default_security_sensitive_path_patterns() -> Vec<String> {
    [
        "auth",
        "admin",
        "security",
        "secret",
        "secrets",
        "payment",
        "payments",
        "billing",
        "stripe",
        "deploy",
        ".github/workflows",
        "session-runtime",
        "session-orchestrator",
        "runtime",
        "middleware",
    ]
    .into_iter()
    .map(str::to_owned)
    .collect()
}

fn toml_scope_string_array(scope: &toml::Value, key: &str) -> Result<Vec<String>> {
    match scope.get(key) {
        Some(value) => {
            let array = value
                .as_array()
                .with_context(|| format!("scope.{key} must be an array"))?;
            let mut out = Vec::new();
            for item in array {
                let text = item
                    .as_str()
                    .map(str::trim)
                    .filter(|value| !value.is_empty())
                    .with_context(|| format!("scope.{key} items must be non-empty strings"))?;
                out.push(text.to_owned());
            }
            Ok(out)
        }
        None => Ok(Vec::new()),
    }
}

fn toml_scope_string(scope: &toml::Value, key: &str, default: &str) -> Result<String> {
    match scope.get(key) {
        Some(value) => {
            let text = value
                .as_str()
                .map(str::trim)
                .with_context(|| format!("scope.{key} must be a string"))?;
            if text.is_empty() {
                bail!("scope.{key} must not be empty");
            }
            Ok(text.to_owned())
        }
        None => Ok(default.to_owned()),
    }
}

fn toml_scope_bool(scope: &toml::Value, key: &str, default: bool) -> Result<bool> {
    match scope.get(key) {
        Some(value) => value
            .as_bool()
            .with_context(|| format!("scope.{key} must be a boolean")),
        None => Ok(default),
    }
}

fn load_scope_registry(conn: &Connection, target_id: &str) -> Result<Value> {
    let path = target_scopes_path(conn, target_id)?;
    if !path.exists() {
        return Ok(json!({
            "status": "missing",
            "path": display_path(&path),
            "enabled_count": 0,
            "total_count": 0,
            "scopes": [],
        }));
    }
    let text = fs::read_to_string(&path)
        .with_context(|| format!("failed to read scope registry {}", display_path(&path)))?;
    let parsed: toml::Value = text
        .parse()
        .with_context(|| format!("scope registry TOML is invalid: {}", display_path(&path)))?;
    let scopes = parsed
        .get("scopes")
        .and_then(toml::Value::as_array)
        .with_context(|| {
            format!(
                "scope registry {} is missing [[scopes]] entries",
                display_path(&path)
            )
        })?;
    let mut seen = BTreeSet::new();
    let mut enabled = Vec::new();
    let mut total_count = 0usize;
    for scope in scopes {
        total_count += 1;
        let id = toml_scope_string(scope, "id", "")?;
        if id.is_empty() {
            bail!(
                "scope.id must be a non-empty string in {}",
                display_path(&path)
            );
        }
        if !seen.insert(id.clone()) {
            bail!("duplicate scope id in {}: {id}", display_path(&path));
        }
        let title = toml_scope_string(scope, "title", &id)?;
        let kind = toml_scope_string(scope, "kind", "repo_discovery")?;
        let paths = toml_scope_string_array(scope, "paths")?;
        let tests = toml_scope_string_array(scope, "tests")?;
        let risk = toml_scope_string(scope, "risk", "medium")?;
        let thread_reuse = toml_scope_string(scope, "thread_reuse", "per_scope")?;
        let scan_policy = toml_scope_string(scope, "scan_policy", "diff_or_periodic")?;
        let is_enabled = toml_scope_bool(scope, "enabled", true)?;
        let security_relevant = toml_scope_bool(scope, "security_relevant", false)?;
        let security_signals = toml_scope_string_array(scope, "security_signals")?;
        let trust_boundaries = toml_scope_string_array(scope, "trust_boundaries")?;
        let data_classes = toml_scope_string_array(scope, "data_classes")?;
        let external_entrypoints = toml_scope_string_array(scope, "external_entrypoints")?;
        let external_side_effects = toml_scope_string_array(scope, "external_side_effects")?;
        if !is_enabled {
            continue;
        }
        enabled.push(json!({
            "id": id,
            "title": title,
            "kind": kind,
            "paths": paths,
            "tests": tests,
            "risk": risk,
            "thread_reuse": thread_reuse,
            "scan_policy": scan_policy,
            "enabled": true,
            "security_relevant": security_relevant,
            "security_signals": security_signals,
            "trust_boundaries": trust_boundaries,
            "data_classes": data_classes,
            "external_entrypoints": external_entrypoints,
            "external_side_effects": external_side_effects,
        }));
    }
    Ok(json!({
        "status": "loaded",
        "path": display_path(&path),
        "enabled_count": enabled.len(),
        "total_count": total_count,
        "scopes": enabled,
    }))
}

fn discovery_policy(conn: &Connection, target_id: &str) -> Result<Value> {
    let config_path = target_config_path(conn, target_id)?;
    let config = target_config(conn, target_id)?;
    let section = config.get("discovery");
    let allow_parallel_read_only = toml_optional_bool(section, "allow_parallel_read_only", false)?;
    let max_parallel_workorders = toml_optional_i64(section, "max_parallel_workorders", 1)?;
    let max_new_workorders_per_heartbeat =
        toml_optional_i64(section, "max_new_workorders_per_heartbeat", 1)?;
    if max_parallel_workorders < 1 {
        bail!("optional [discovery].max_parallel_workorders must be at least 1");
    }
    if max_new_workorders_per_heartbeat < 1 {
        bail!("optional [discovery].max_new_workorders_per_heartbeat must be at least 1");
    }
    let mut shards = toml_string_array(section, "shards");
    if shards.is_empty() {
        shards = default_discovery_shards();
    }
    let scope_registry = load_scope_registry(conn, target_id)?;
    let registry_scopes = scope_registry
        .get("scopes")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    if !registry_scopes.is_empty() {
        shards = registry_scopes
            .iter()
            .filter_map(|scope| scope.get("id").and_then(Value::as_str))
            .map(str::to_owned)
            .collect();
    }
    Ok(json!({
        "config_path": display_path(&config_path),
        "allow_parallel_read_only": allow_parallel_read_only,
        "max_parallel_workorders": max_parallel_workorders,
        "max_new_workorders_per_heartbeat": max_new_workorders_per_heartbeat,
        "rescan_quiet_same_head": toml_optional_bool(section, "rescan_quiet_same_head", false)?,
        "scope_registry": scope_registry,
        "scopes": registry_scopes,
        "shards": shards,
    }))
}

fn security_policy(conn: &Connection, target_id: &str) -> Result<Value> {
    let config_path = target_config_path(conn, target_id)?;
    let config = target_config(conn, target_id)?;
    let section = config.get("security");
    let mut sensitive_terms = toml_string_array(section, "sensitive_terms");
    if sensitive_terms.is_empty() {
        sensitive_terms = default_security_sensitive_terms();
    }
    let mut sensitive_path_patterns = toml_string_array(section, "sensitive_path_patterns");
    if sensitive_path_patterns.is_empty() {
        sensitive_path_patterns = default_security_sensitive_path_patterns();
    }
    Ok(json!({
        "config_path": display_path(&config_path),
        "mode": toml_string(section, "mode", "auto"),
        "auto_threat_model": toml_bool(section, "auto_threat_model", true),
        "threat_model_on_surface_change": toml_bool(
            section,
            "threat_model_on_surface_change",
            true,
        ),
        "threat_model_min_surface_count": toml_i64(section, "threat_model_min_surface_count", 1),
        "scan_on_high_risk_findings": toml_bool(section, "scan_on_high_risk_findings", true),
        "require_security_review_before_fix": toml_bool(
            section,
            "require_security_review_before_fix",
            true,
        ),
        "plugin_preferred": toml_bool(section, "plugin_preferred", true),
        "fallback_local_review": toml_bool(section, "fallback_local_review", true),
        "report_root": toml_string(section, "report_root", "reports/security"),
        "sensitive_terms": sensitive_terms,
        "sensitive_path_patterns": sensitive_path_patterns,
    }))
}

fn autonomy_policy(conn: &Connection, target_id: &str) -> Result<Value> {
    let config_path = target_config_path(conn, target_id)?;
    let config = target_config(conn, target_id)?;
    let section = toml_required_section(&config, "autonomy", &config_path)?;
    let profile = workspace::normalize_target_profile(&toml_required_string(
        section, "autonomy", "profile",
    )?)?;
    let preset_source = toml_required_string(section, "autonomy", "preset_source")?;
    let profile_is_preset_only = toml_required_bool(section, "autonomy", "profile_is_preset_only")?;
    if !profile_is_preset_only {
        bail!("required [autonomy].profile_is_preset_only must be true");
    }
    let max_dispatches_per_heartbeat =
        toml_required_i64(section, "autonomy", "max_dispatches_per_heartbeat")?;
    if max_dispatches_per_heartbeat < 1 {
        bail!("required [autonomy].max_dispatches_per_heartbeat must be at least 1");
    }
    Ok(json!({
        "config_path": display_path(&config_path),
        "profile": profile,
        "preset_source": preset_source,
        "profile_is_preset_only": profile_is_preset_only,
        "can_create_workorders": toml_required_bool(section, "autonomy", "can_create_workorders")?,
        "can_dispatch_workers": toml_required_bool(section, "autonomy", "can_dispatch_workers")?,
        "can_propose_changes": toml_required_bool(section, "autonomy", "can_propose_changes")?,
        "can_edit_worktree": toml_required_bool(section, "autonomy", "can_edit_worktree")?,
        "can_run_tests": toml_required_bool(section, "autonomy", "can_run_tests")?,
        "can_refactor": toml_required_bool(section, "autonomy", "can_refactor")?,
        "can_change_dependencies": toml_required_bool(section, "autonomy", "can_change_dependencies")?,
        "can_integrate": toml_required_bool(section, "autonomy", "can_integrate")?,
        "can_push": toml_required_bool(section, "autonomy", "can_push")?,
        "can_deploy": toml_required_bool(section, "autonomy", "can_deploy")?,
        "can_publish": toml_required_bool(section, "autonomy", "can_publish")?,
        "can_edit_local_high_risk_paths": toml_required_bool(section, "autonomy", "can_edit_local_high_risk_paths")?,
        "max_dispatches_per_heartbeat": max_dispatches_per_heartbeat,
    }))
}

pub fn target_language_policy(conn: &Connection, target_id: &str) -> Result<Value> {
    let config_path = target_config_path(conn, target_id)?;
    let config = target_config(conn, target_id)?;
    let section = toml_required_section(&config, "language_policy", &config_path)?;
    Ok(json!({
        "config_path": display_path(&config_path),
        "prompt_language": workspace::normalize_language_code(
            "prompt_language",
            &toml_required_string(section, "language_policy", "prompt_language")?
        )?,
        "final_response_language": workspace::normalize_language_code(
            "final_response_language",
            &toml_required_string(section, "language_policy", "final_response_language")?
        )?,
        "result_summary_language": workspace::normalize_language_code(
            "result_summary_language",
            &toml_required_string(section, "language_policy", "result_summary_language")?
        )?,
        "purpose": "Keep operational prompts compact while controlling user-facing output language.",
    }))
}

fn integration_policy(conn: &Connection, target_id: &str) -> Result<Value> {
    let config = target_config(conn, target_id)?;
    let section = config.get("integration_policy");
    let config_path = target_config_path(conn, target_id)?;
    Ok(json!({
        "config_path": display_path(&config_path),
        "auto_merge": toml_bool(section, "auto_merge", false),
        "auto_commit": toml_bool(section, "auto_commit", true),
        "mode": toml_string(section, "mode", "fast_forward_only"),
        "canonical_branch": toml_string(section, "canonical_branch", ""),
        "canonical_branch_source": toml_string(section, "canonical_branch_source", "unresolved"),
        "canonical_dirty_policy": toml_string(section, "canonical_dirty_policy", "checkpoint"),
        "canonical_auto_commit": toml_bool(section, "canonical_auto_commit", true),
        "canonical_checkpoint_include_untracked": toml_bool(
            section,
            "canonical_checkpoint_include_untracked",
            true,
        ),
        "worker_base": toml_string(section, "worker_base", "canonical_head"),
        "worktree_sync": toml_string(section, "worktree_sync", "rebase_onto_canonical"),
        "post_integrate_worktree_sync": toml_bool(section, "post_integrate_worktree_sync", true),
        "push_policy": toml_string(section, "push_policy", "never"),
        "requires_user_confirmation": toml_bool(section, "requires_user_confirmation", true),
        "dirty_requires_user_confirmation": toml_bool(
            section,
            "dirty_requires_user_confirmation",
            false,
        ),
        "canonical_checkpoint_mode": toml_string(
            section,
            "canonical_checkpoint_mode",
            "classify_and_commit",
        ),
        "canonical_checkpoint_unknown_policy": toml_string(
            section,
            "canonical_checkpoint_unknown_policy",
            "commit_misc",
        ),
        "canonical_checkpoint_high_risk_policy": toml_string(
            section,
            "canonical_checkpoint_high_risk_policy",
            "commit_separately",
        ),
        "canonical_checkpoint_secret_policy": toml_string(
            section,
            "canonical_checkpoint_secret_policy",
            "needs_user",
        ),
        "canonical_checkpoint_large_file_policy": toml_string(
            section,
            "canonical_checkpoint_large_file_policy",
            "needs_user",
        ),
        "canonical_checkpoint_max_file_bytes": toml_i64(
            section,
            "canonical_checkpoint_max_file_bytes",
            10_485_760,
        ),
        "canonical_checkpoint_max_files_per_commit": toml_i64(
            section,
            "canonical_checkpoint_max_files_per_commit",
            50,
        ),
        "required_tests": toml_string_array(section, "required_tests"),
        "high_risk_path_patterns": toml_string_array(section, "high_risk_path_patterns"),
    }))
}

fn latest_result_for_workorder(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
) -> Result<Option<Value>> {
    conn.query_row(
        "SELECT id, status, summary, next_action, created_at
         FROM results
         WHERE target_id = ?1 AND workorder_id = ?2
         ORDER BY id DESC
         LIMIT 1",
        params![target_id, workorder_id],
        |row| {
            Ok(json!({
                "id": row.get::<_, i64>(0)?,
                "status": row.get::<_, String>(1)?,
                "summary": row.get::<_, String>(2)?,
                "next_action": row.get::<_, String>(3)?,
                "created_at": row.get::<_, String>(4)?,
            }))
        },
    )
    .optional()
    .context("failed to query latest workorder result")
}

fn result_allows_integration(status: &str) -> bool {
    matches!(status, "fixed" | "tests_passed")
}

fn followup_kind_for_result_status(status: &str) -> Option<&'static str> {
    match status {
        "discovery_findings" => Some("maintenance_fix"),
        "security_finding" => Some("maintenance_fix"),
        "threat_model_findings" => Some("maintenance_fix"),
        "needs_more_investigation" => Some("repo_discovery"),
        "safe_fix_candidate" => Some("maintenance_fix"),
        _ => None,
    }
}

fn followup_title_for_result_status(status: &str) -> &'static str {
    match status {
        "discovery_findings" => "Follow up on discovery findings",
        "security_finding" => "Follow up on security finding",
        "threat_model_findings" => "Follow up on threat model findings",
        "needs_more_investigation" => "Continue repository investigation",
        "safe_fix_candidate" => "Review safe fix candidate",
        _ => "Follow up on worker result",
    }
}

fn collect_json_strings(value: &Value, out: &mut Vec<String>) {
    match value {
        Value::String(text) => {
            let text = text.trim();
            if !text.is_empty() {
                out.push(text.to_owned());
            }
        }
        Value::Array(values) => {
            for item in values {
                collect_json_strings(item, out);
            }
        }
        Value::Object(map) => {
            for (key, item) in map {
                out.push(key.to_owned());
                collect_json_strings(item, out);
            }
        }
        _ => {}
    }
}

fn security_policy_auto_enabled(policy: &Value) -> bool {
    matches!(
        policy.get("mode").and_then(Value::as_str).unwrap_or("auto"),
        "auto" | "enabled" | "on"
    )
}

fn security_escalation_for_result(
    result_status: &str,
    result: &Value,
    policy: &Value,
) -> Option<Value> {
    if !matches!(
        result_status,
        "discovery_findings" | "needs_more_investigation"
    ) {
        return None;
    }
    if !security_policy_auto_enabled(policy)
        || !policy
            .get("scan_on_high_risk_findings")
            .and_then(Value::as_bool)
            .unwrap_or(true)
    {
        return None;
    }

    let mut strings = Vec::new();
    collect_json_strings(result, &mut strings);
    let joined = strings.join("\n").to_ascii_lowercase();
    let terms: Vec<String> = policy
        .get("sensitive_terms")
        .and_then(Value::as_array)
        .map(|values| {
            values
                .iter()
                .filter_map(Value::as_str)
                .map(str::trim)
                .filter(|value| !value.is_empty())
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_else(default_security_sensitive_terms);
    let mut matched_terms: Vec<String> = terms
        .iter()
        .filter(|term| joined.contains(&term.to_ascii_lowercase()))
        .cloned()
        .collect();
    matched_terms.sort();
    matched_terms.dedup();

    let path_patterns: Vec<String> = policy
        .get("sensitive_path_patterns")
        .and_then(Value::as_array)
        .map(|values| {
            values
                .iter()
                .filter_map(Value::as_str)
                .map(str::trim)
                .filter(|value| !value.is_empty())
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_else(default_security_sensitive_path_patterns);
    let mut matched_path_patterns: Vec<String> = path_patterns
        .iter()
        .filter(|pattern| {
            strings
                .iter()
                .any(|candidate| path_matches_risk_pattern(candidate, pattern))
        })
        .cloned()
        .collect();
    matched_path_patterns.sort();
    matched_path_patterns.dedup();

    if matched_terms.is_empty() && matched_path_patterns.is_empty() {
        return None;
    }

    Some(json!({
        "reason": "security_sensitive_discovery_finding",
        "source_status": result_status,
        "matched_terms": matched_terms,
        "matched_path_patterns": matched_path_patterns,
        "plugin_preferred": policy
            .get("plugin_preferred")
            .and_then(Value::as_bool)
            .unwrap_or(true),
        "fallback_local_review": policy
            .get("fallback_local_review")
            .and_then(Value::as_bool)
            .unwrap_or(true),
        "report_root": policy
            .get("report_root")
            .and_then(Value::as_str)
            .unwrap_or("reports/security"),
    }))
}

fn value_string_array_field(value: &Value, key: &str) -> Vec<String> {
    value
        .get(key)
        .and_then(Value::as_array)
        .map(|values| {
            values
                .iter()
                .filter_map(Value::as_str)
                .map(str::trim)
                .filter(|value| !value.is_empty())
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default()
}

fn push_unique_string(values: &mut Vec<String>, value: &str) {
    if !values.iter().any(|existing| existing == value) {
        values.push(value.to_owned());
    }
}

fn stable_hash_json(value: &Value) -> String {
    let text = serde_json::to_string(value).unwrap_or_else(|_| "null".to_owned());
    let mut hash: u64 = 0xcbf29ce484222325;
    for byte in text.as_bytes() {
        hash ^= u64::from(*byte);
        hash = hash.wrapping_mul(0x100000001b3);
    }
    format!("{hash:016x}")
}

fn security_surface_from_scope(scope: &Value, security: &Value) -> Option<Value> {
    let explicit_relevant = scope
        .get("security_relevant")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let high_risk = scope
        .get("risk")
        .and_then(Value::as_str)
        .is_some_and(|risk| risk.eq_ignore_ascii_case("high"));
    let inferred = security_escalation_for_result("discovery_findings", scope, security);
    if !explicit_relevant && !high_risk && inferred.is_none() {
        return None;
    }

    let mut signals = value_string_array_field(scope, "security_signals");
    if high_risk {
        push_unique_string(&mut signals, "high_risk_scope");
    }
    if let Some(inferred) = inferred.as_ref() {
        for key in ["matched_terms", "matched_path_patterns"] {
            for value in inferred
                .get(key)
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
            {
                push_unique_string(&mut signals, value);
            }
        }
    }

    let mut trust_boundaries = value_string_array_field(scope, "trust_boundaries");
    let mut data_classes = value_string_array_field(scope, "data_classes");
    let external_entrypoints = value_string_array_field(scope, "external_entrypoints");
    let external_side_effects = value_string_array_field(scope, "external_side_effects");
    if trust_boundaries.is_empty() && !signals.is_empty() {
        trust_boundaries.push("inferred security boundary from scope metadata".to_owned());
    }
    if data_classes.is_empty() && !signals.is_empty() {
        data_classes
            .push("target-specific data identified by security surface inference".to_owned());
    }

    Some(json!({
        "scope_id": scope.get("id").and_then(Value::as_str).unwrap_or("unknown"),
        "title": scope.get("title").and_then(Value::as_str).unwrap_or("Security surface"),
        "risk": scope.get("risk").and_then(Value::as_str).unwrap_or("medium"),
        "paths": scope.get("paths").cloned().unwrap_or_else(|| json!([])),
        "tests": scope.get("tests").cloned().unwrap_or_else(|| json!([])),
        "signals": signals,
        "trust_boundaries": trust_boundaries,
        "data_classes": data_classes,
        "external_entrypoints": external_entrypoints,
        "external_side_effects": external_side_effects,
    }))
}

fn security_surface_model(discovery: &Value, security: &Value) -> Value {
    let mut surfaces: Vec<Value> = discovery
        .get("scopes")
        .and_then(Value::as_array)
        .map(|scopes| {
            scopes
                .iter()
                .filter_map(|scope| security_surface_from_scope(scope, security))
                .collect()
        })
        .unwrap_or_default();
    surfaces.sort_by(|left, right| {
        left.get("scope_id")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .cmp(
                right
                    .get("scope_id")
                    .and_then(Value::as_str)
                    .unwrap_or_default(),
            )
    });
    let hash_payload = json!({
        "version": 1,
        "surfaces": surfaces,
    });
    let surface_hash = stable_hash_json(&hash_payload);
    json!({
        "status": if surfaces.is_empty() { "empty" } else { "ok" },
        "source": "scope_registry",
        "surface_count": surfaces.len(),
        "surface_hash": surface_hash,
        "surfaces": surfaces,
    })
}

fn worker_registered_for_kind(conn: &Connection, target_id: &str, kind: &str) -> Result<bool> {
    let workers = list_workers(conn, target_id)?;
    let Some(rows) = workers.get("workers").and_then(Value::as_array) else {
        return Ok(false);
    };
    Ok(rows.iter().any(|worker| {
        worker.get("status").and_then(Value::as_str) == Some("active")
            && worker_allows_kind(worker, kind)
            && worker_is_dispatchable_for_kind(worker, kind)
    }))
}

fn threat_model_runner_payload_for_surface(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
    surface_hash: &str,
) -> Result<Option<Value>> {
    let mut statement = conn.prepare(
        "SELECT command_json
         FROM runner_runs
         WHERE target_id = ?1 AND workorder_id = ?2
         ORDER BY id DESC",
    )?;
    let rows = statement.query_map(params![target_id, workorder_id], |row| {
        let command_text: String = row.get(0)?;
        Ok(serde_json::from_str::<Value>(&command_text).unwrap_or_else(|_| json!({})))
    })?;
    for row in rows {
        let command = row?;
        let Some(payload) = command.pointer("/workorder/payload") else {
            continue;
        };
        if payload.get("security_surface_hash").and_then(Value::as_str) == Some(surface_hash) {
            return Ok(Some(payload.clone()));
        }
    }
    Ok(None)
}

fn existing_threat_model_for_surface(
    conn: &Connection,
    target_id: &str,
    surface_hash: &str,
    exact_surface_hash: bool,
) -> Result<Option<Value>> {
    let mut statement = conn.prepare(
        "SELECT id, status, title, payload_json, created_at, updated_at
         FROM workorders
         WHERE target_id = ?1 AND kind = 'threat_model'
         ORDER BY created_at DESC, id DESC",
    )?;
    let rows = statement.query_map(params![target_id], |row| {
        let payload_text: String = row.get(3)?;
        let payload: Value = serde_json::from_str(&payload_text).unwrap_or_else(|_| json!({}));
        Ok(json!({
            "id": row.get::<_, String>(0)?,
            "status": row.get::<_, String>(1)?,
            "title": row.get::<_, String>(2)?,
            "payload": payload,
            "created_at": row.get::<_, String>(4)?,
            "updated_at": row.get::<_, String>(5)?,
        }))
    })?;
    for row in rows {
        let row = row?;
        let status = row
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or_default();
        if matches!(status, "failed" | "stale_or_invalid") {
            continue;
        }
        if !exact_surface_hash {
            return Ok(Some(row));
        }
        if row
            .pointer("/payload/security_surface_hash")
            .and_then(Value::as_str)
            == Some(surface_hash)
        {
            return Ok(Some(row));
        }
        let workorder_id = row.get("id").and_then(Value::as_str).unwrap_or_default();
        if let Some(payload) =
            threat_model_runner_payload_for_surface(conn, target_id, workorder_id, surface_hash)?
        {
            let mut enriched = row;
            if let Some(object) = enriched.as_object_mut() {
                object.insert("payload".to_owned(), payload);
                object.insert("dedupe_source".to_owned(), json!("runner_command"));
            }
            return Ok(Some(enriched));
        }
    }
    Ok(None)
}

fn create_pending_threat_model_workorder(
    conn: &Connection,
    target_id: &str,
    dry_run: bool,
) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let security = security_policy(conn, target_id)?;
    if !security_policy_auto_enabled(&security)
        || !security
            .get("auto_threat_model")
            .and_then(Value::as_bool)
            .unwrap_or(true)
    {
        return Ok(json!({
            "status": "skipped",
            "reason": "auto_threat_model_disabled",
            "target_id": target_id,
        }));
    }
    if !worker_registered_for_kind(conn, target_id, "threat_model")? {
        return Ok(json!({
            "status": "skipped",
            "reason": "security_worker_unavailable",
            "target_id": target_id,
            "required_workorder_kind": "threat_model",
        }));
    }

    let discovery = discovery_policy(conn, target_id)?;
    let surface_model = security_surface_model(&discovery, &security);
    let surface_count = surface_model
        .get("surface_count")
        .and_then(Value::as_u64)
        .unwrap_or(0);
    let min_surface_count = security
        .get("threat_model_min_surface_count")
        .and_then(Value::as_i64)
        .unwrap_or(1)
        .max(1) as u64;
    if surface_count < min_surface_count {
        return Ok(json!({
            "status": "skipped",
            "reason": "no_security_surfaces",
            "target_id": target_id,
            "surface_model": surface_model,
            "min_surface_count": min_surface_count,
        }));
    }

    let surface_hash = surface_model
        .get("surface_hash")
        .and_then(Value::as_str)
        .context("security surface hash is missing")?;
    let exact_surface_hash = security
        .get("threat_model_on_surface_change")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    if let Some(existing) =
        existing_threat_model_for_surface(conn, target_id, surface_hash, exact_surface_hash)?
    {
        return Ok(json!({
            "status": "skipped",
            "reason": "threat_model_current",
            "target_id": target_id,
            "existing_workorder": existing,
            "surface_model": surface_model,
        }));
    }

    let current_head = current_target_head(conn, target_id)?;
    let report_root = security
        .get("report_root")
        .and_then(Value::as_str)
        .unwrap_or("reports/security");
    let workorder_id = format!(
        "threat-model-{}-{}",
        Utc::now().timestamp_millis(),
        &surface_hash[..8]
    );
    let payload = json!({
        "created_by": "security_policy",
        "mode": "threat_model",
        "read_only": true,
        "preferred_worker": "security-auditor",
        "target_head": current_head,
        "security_surface_hash": surface_hash,
        "security_surface_model": surface_model,
        "report_root": report_root,
        "plugin_preferred": security
            .get("plugin_preferred")
            .and_then(Value::as_bool)
            .unwrap_or(true),
        "fallback_local_review": security
            .get("fallback_local_review")
            .and_then(Value::as_bool)
            .unwrap_or(true),
    });
    if dry_run {
        return Ok(json!({
            "status": "planned",
            "target_id": target_id,
            "action": "create_threat_model_workorder",
            "workorder_id": workorder_id,
            "kind": "threat_model",
            "title": "Create or refresh target threat model",
            "payload": payload,
        }));
    }
    let created = create_workorder(
        conn,
        target_id,
        &workorder_id,
        "threat_model",
        "Create or refresh target threat model",
        payload,
    )?;
    Ok(json!({
        "status": "created",
        "target_id": target_id,
        "workorder": created,
    }))
}

fn workorder_exists(conn: &Connection, target_id: &str, workorder_id: &str) -> Result<bool> {
    let exists: Option<String> = conn
        .query_row(
            "SELECT id FROM workorders WHERE target_id = ?1 AND id = ?2",
            params![target_id, workorder_id],
            |row| row.get(0),
        )
        .optional()?;
    Ok(exists.is_some())
}

fn parse_json_object_text(text: Option<String>) -> Value {
    text.and_then(|value| serde_json::from_str::<Value>(&value).ok())
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({}))
}

fn normalized_string(value: Option<&str>) -> Option<String> {
    value
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned)
}

fn command_reviewed_head(command: &Value) -> Option<String> {
    [
        "/worktree/git/head",
        "/worktree/head",
        "/worktree/base_head",
        "/target/git/head",
        "/target/head",
    ]
    .iter()
    .find_map(|pointer| normalized_string(command.pointer(pointer).and_then(Value::as_str)))
}

fn source_head_from_workorder_payload(payload: &Value) -> Option<String> {
    [
        "/reviewed_head",
        "/current_head",
        "/source_head",
        "/target_head",
        "/source_result/source_scan/last_scan_head",
        "/source_result/payload/target_head",
    ]
    .iter()
    .find_map(|pointer| normalized_string(payload.pointer(pointer).and_then(Value::as_str)))
}

fn pending_result_followups(conn: &Connection, target_id: &str) -> Result<Vec<Value>> {
    let mut results_by_id = BTreeMap::new();
    let mut scope_statement = conn.prepare(
        "SELECT r.id, r.workorder_id, r.status, r.summary, r.next_action, r.payload_json, r.created_at,
                ss.scope_id, ss.last_scan_head, ss.last_scan_at, ss.last_workorder_id,
                w.kind, w.payload_json,
                (
                    SELECT rr.command_json
                    FROM runner_runs rr
                    WHERE rr.target_id = r.target_id AND rr.workorder_id = r.workorder_id
                    ORDER BY rr.id DESC
                    LIMIT 1
                )
         FROM scope_states ss
         JOIN results r
           ON r.target_id = ss.target_id AND r.id = ss.last_result_id
         LEFT JOIN workorders w
           ON w.target_id = r.target_id AND w.id = r.workorder_id
         WHERE r.target_id = ?1 AND r.next_action = 'create_followup_workorder'
         ORDER BY r.id",
    )?;
    let scope_rows = scope_statement.query_map(params![target_id], |row| {
        let payload_text: String = row.get(5)?;
        let payload: Value = serde_json::from_str(&payload_text).unwrap_or_else(|_| json!({}));
        let scope_id: Option<String> = row.get(7)?;
        let last_scan_head: Option<String> = row.get(8)?;
        let last_scan_at: Option<String> = row.get(9)?;
        let last_workorder_id: Option<String> = row.get(10)?;
        let workorder_kind: Option<String> = row.get(11)?;
        let workorder_payload = parse_json_object_text(row.get(12)?);
        let runner_command = parse_json_object_text(row.get(13)?);
        let reviewed_head = command_reviewed_head(&runner_command)
            .or_else(|| source_head_from_workorder_payload(&workorder_payload));
        Ok(json!({
            "id": row.get::<_, i64>(0)?,
            "workorder_id": row.get::<_, String>(1)?,
            "status": row.get::<_, String>(2)?,
            "summary": row.get::<_, String>(3)?,
            "next_action": row.get::<_, String>(4)?,
            "payload": payload,
            "created_at": row.get::<_, String>(6)?,
            "candidate_source": "latest_scope_state",
            "workorder_kind": workorder_kind,
            "workorder_payload": workorder_payload,
            "reviewed_head": reviewed_head,
            "source_scan": {
                "scope_id": scope_id,
                "last_scan_head": last_scan_head,
                "last_scan_at": last_scan_at,
                "last_workorder_id": last_workorder_id,
            },
        }))
    })?;
    for row in scope_rows {
        let result = row?;
        let result_id = result
            .get("id")
            .and_then(Value::as_i64)
            .context("scope followup result id is missing")?;
        results_by_id.insert(result_id, result);
    }

    let mut validated_statement = conn.prepare(
        "SELECT r.id, r.workorder_id, r.status, r.summary, r.next_action, r.payload_json, r.created_at,
                w.kind, w.payload_json,
                (
                    SELECT rr.command_json
                    FROM runner_runs rr
                    WHERE rr.target_id = r.target_id AND rr.workorder_id = r.workorder_id
                    ORDER BY rr.id DESC
                    LIMIT 1
                )
         FROM results r
         LEFT JOIN workorders w
           ON w.target_id = r.target_id AND w.id = r.workorder_id
         WHERE r.target_id = ?1
           AND r.next_action = 'create_followup_workorder'
           AND r.status IN ('security_finding', 'threat_model_findings', 'safe_fix_candidate')
         ORDER BY r.id",
    )?;
    let validated_rows = validated_statement.query_map(params![target_id], |row| {
        let payload_text: String = row.get(5)?;
        let payload: Value = serde_json::from_str(&payload_text).unwrap_or_else(|_| json!({}));
        let workorder_kind: Option<String> = row.get(7)?;
        let workorder_payload = parse_json_object_text(row.get(8)?);
        let runner_command = parse_json_object_text(row.get(9)?);
        let reviewed_head = command_reviewed_head(&runner_command)
            .or_else(|| source_head_from_workorder_payload(&workorder_payload));
        Ok(json!({
            "id": row.get::<_, i64>(0)?,
            "workorder_id": row.get::<_, String>(1)?,
            "status": row.get::<_, String>(2)?,
            "summary": row.get::<_, String>(3)?,
            "next_action": row.get::<_, String>(4)?,
            "payload": payload,
            "created_at": row.get::<_, String>(6)?,
            "candidate_source": "validated_result",
            "workorder_kind": workorder_kind,
            "workorder_payload": workorder_payload,
            "reviewed_head": reviewed_head,
        }))
    })?;
    for row in validated_rows {
        let result = row?;
        let result_id = result
            .get("id")
            .and_then(Value::as_i64)
            .context("validated followup result id is missing")?;
        results_by_id.entry(result_id).or_insert(result);
    }
    let mut results: Vec<Value> = results_by_id.into_values().collect();
    results.sort_by_key(|result| result.get("id").and_then(Value::as_i64).unwrap_or_default());
    Ok(results)
}

fn source_scan_head(result: &Value) -> Option<String> {
    [
        "/reviewed_head",
        "/payload/reviewed_head",
        "/source_scan/last_scan_head",
        "/payload/target_head",
        "/workorder_payload/current_head",
        "/workorder_payload/source_head",
        "/workorder_payload/source_result/source_scan/last_scan_head",
        "/workorder_payload/source_result/payload/target_head",
    ]
    .iter()
    .find_map(|pointer| normalized_string(result.pointer(pointer).and_then(Value::as_str)))
}

fn current_target_head(conn: &Connection, target_id: &str) -> Result<String> {
    let target = target_payload(conn, target_id)?;
    let repo_path = PathBuf::from(value_string(&target, "/repo_path", "target repo path")?);
    git_required(
        &repo_path,
        &["rev-parse", "HEAD"],
        "failed to inspect target repository HEAD",
    )
}

fn create_pending_followup_workorders(
    conn: &Connection,
    target_id: &str,
    dry_run: bool,
) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let results = pending_result_followups(conn, target_id)?;
    let security = security_policy(conn, target_id)?;
    let mut followups = Vec::new();
    let mut current_head: Option<String> = None;
    for result in results {
        let result_id = result
            .get("id")
            .and_then(Value::as_i64)
            .context("result id is missing")?;
        let source_workorder_id = result
            .get("workorder_id")
            .and_then(Value::as_str)
            .context("result workorder_id is missing")?;
        let result_status = result
            .get("status")
            .and_then(Value::as_str)
            .context("result status is missing")?;
        let followup_workorder_id = format!("followup-{source_workorder_id}-{result_id}");
        let Some(mut kind) = followup_kind_for_result_status(result_status) else {
            followups.push(json!({
                "status": "skipped",
                "reason": "unsupported_result_status",
                "source_result_id": result_id,
                "source_workorder_id": source_workorder_id,
                "source_status": result_status,
            }));
            continue;
        };
        let security_escalation = security_escalation_for_result(result_status, &result, &security);
        if security_escalation.is_some()
            && security
                .get("require_security_review_before_fix")
                .and_then(Value::as_bool)
                .unwrap_or(true)
        {
            kind = "security_review";
        }
        let title = if kind == "security_review" && security_escalation.is_some() {
            "Review discovery finding with Codex Security"
        } else {
            followup_title_for_result_status(result_status)
        };
        if workorder_exists(conn, target_id, &followup_workorder_id)? {
            followups.push(json!({
                "status": "skipped",
                "reason": "followup_exists",
                "source_result_id": result_id,
                "source_workorder_id": source_workorder_id,
                "workorder_id": followup_workorder_id,
                "kind": kind,
            }));
            continue;
        }
        let result_source_head = source_scan_head(&result);
        let Some(source_head) = result_source_head.as_deref() else {
            followups.push(json!({
                "status": "skipped",
                "reason": "unversioned_source_head",
                "source_result_id": result_id,
                "source_workorder_id": source_workorder_id,
                "source_status": result_status,
                "workorder_id": followup_workorder_id,
                "kind": kind,
                "source_head": Value::Null,
                "source_scan": result.get("source_scan").cloned().unwrap_or(Value::Null),
                "recommended_action": "rerun_discovery_before_followup",
            }));
            continue;
        };
        let head = match current_head.as_deref() {
            Some(head) => head.to_owned(),
            None => {
                let head = current_target_head(conn, target_id)?;
                current_head = Some(head.clone());
                head
            }
        };
        if head != source_head {
            followups.push(json!({
                "status": "skipped",
                "reason": "stale_source_head",
                "source_result_id": result_id,
                "source_workorder_id": source_workorder_id,
                "source_status": result_status,
                "workorder_id": followup_workorder_id,
                "kind": kind,
                "source_head": source_head,
                "current_head": head,
                "source_scan": result.get("source_scan").cloned().unwrap_or(Value::Null),
                "recommended_action": "rerun_discovery_before_followup",
            }));
            continue;
        }
        let mut payload = json!({
            "created_by": "result_next_action",
            "source_result": result,
            "source_result_id": result_id,
            "source_workorder_id": source_workorder_id,
            "source_status": result_status,
            "source_head": result_source_head,
            "current_head": head,
            "mode": if kind == "repo_discovery" {
                "observe"
            } else if workorder_is_security_review(kind) {
                "security_review"
            } else {
                "worktree_fix"
            },
        });
        if matches!(result_status, "security_finding" | "threat_model_findings") {
            if let Some(payload) = payload.as_object_mut() {
                payload.insert(
                    "validated_finding".to_owned(),
                    json!({
                        "source": result.get("candidate_source").and_then(Value::as_str).unwrap_or("result"),
                        "result_status": result_status,
                        "source_result_id": result_id,
                        "source_workorder_id": source_workorder_id,
                        "reviewed_head": result_source_head,
                        "promotion": "validated_finding_to_fix",
                    }),
                );
            }
        }
        if let Some(security_escalation) = security_escalation {
            if let Some(payload) = payload.as_object_mut() {
                payload.insert("security_escalation".to_owned(), security_escalation);
                if workorder_is_security_review(kind) {
                    payload.insert("read_only".to_owned(), Value::Bool(true));
                    payload.insert(
                        "preferred_worker".to_owned(),
                        Value::String("security-auditor".to_owned()),
                    );
                }
            }
        }
        if dry_run {
            followups.push(json!({
                "status": "planned",
                "source_result_id": result_id,
                "source_workorder_id": source_workorder_id,
                "workorder_id": followup_workorder_id,
                "kind": kind,
                "title": title,
                "payload": payload,
            }));
            continue;
        }
        let created = create_workorder(
            conn,
            target_id,
            &followup_workorder_id,
            kind,
            title,
            payload,
        )?;
        followups.push(json!({
            "status": "created",
            "source_result_id": result_id,
            "source_workorder_id": source_workorder_id,
            "workorder": created,
        }));
    }
    let created_count = followups
        .iter()
        .filter(|item| item.get("status").and_then(Value::as_str) == Some("created"))
        .count();
    let planned_count = followups
        .iter()
        .filter(|item| item.get("status").and_then(Value::as_str) == Some("planned"))
        .count();
    let skipped_count = followups
        .iter()
        .filter(|item| item.get("status").and_then(Value::as_str) == Some("skipped"))
        .count();
    Ok(json!({
        "status": if dry_run { "planned" } else { "ok" },
        "target_id": target_id,
        "dry_run": dry_run,
        "candidate_source": "latest_scope_states_and_validated_results",
        "checked_count": followups.len(),
        "created_count": created_count,
        "planned_count": planned_count,
        "skipped_count": skipped_count,
        "followups": followups,
    }))
}

fn git_status_paths(root: &Path) -> Result<Vec<String>> {
    let output = git_required(
        root,
        &["status", "--porcelain=v1", "-uall"],
        "failed to inspect changed paths",
    )?;
    let mut paths = Vec::new();
    for line in output.lines() {
        let Some((_, path)) = parse_git_status_line(line) else {
            continue;
        };
        if path.is_empty() {
            continue;
        }
        let normalized = path.split(" -> ").last().unwrap_or(path).trim().to_owned();
        paths.push(normalized);
    }
    paths.sort();
    paths.dedup();
    Ok(paths)
}

fn parse_git_status_line(line: &str) -> Option<(&str, &str)> {
    if line.len() >= 4 && line.as_bytes().get(2) == Some(&b' ') {
        return Some((&line[..2], line[3..].trim()));
    }
    if line.len() >= 3 && line.as_bytes().get(1) == Some(&b' ') {
        return Some((&line[..1], line[2..].trim()));
    }
    None
}

fn git_diff_paths(root: &Path, base: &str, head: &str) -> Result<Vec<String>> {
    let range = format!("{base}..{head}");
    let output = git_required(
        root,
        &["diff", "--name-only", &range],
        "failed to inspect diff",
    )?;
    let mut paths: Vec<String> = output
        .lines()
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned)
        .collect();
    paths.sort();
    paths.dedup();
    Ok(paths)
}

fn path_matches_risk_pattern(path: &str, pattern: &str) -> bool {
    let path = path.to_ascii_lowercase();
    let pattern = pattern
        .trim()
        .trim_matches('*')
        .trim_matches('/')
        .to_ascii_lowercase();
    if pattern.is_empty() {
        return false;
    }
    path == pattern
        || path.starts_with(&format!("{pattern}/"))
        || path.contains(&format!("/{pattern}/"))
        || path.ends_with(&format!("/{pattern}"))
        || path.contains(&pattern)
}

fn database_schema_checkpoint_path(path: &str) -> bool {
    let lower = path.replace('\\', "/").to_ascii_lowercase();
    let file_name = lower.rsplit('/').next().unwrap_or(&lower);
    let has_db_segment = lower
        .split('/')
        .any(|segment| matches!(segment, "alembic" | "db" | "database" | "databases"));
    lower.contains("/alembic/versions/")
        || lower.starts_with("alembic/versions/")
        || lower.split('/').any(|segment| segment == "alembic")
        || lower
            .split('/')
            .any(|segment| matches!(segment, "migration" | "migrations"))
        || file_name == "schema.sql"
        || file_name == "schemas.sql"
        || (has_db_segment
            && (file_name.contains("schema")
                || file_name.contains("migration")
                || file_name.ends_with(".sql")))
}

fn high_risk_changed_paths(paths: &[String], policy: &Value) -> Vec<String> {
    let patterns: Vec<String> = policy
        .get("high_risk_path_patterns")
        .and_then(Value::as_array)
        .map(|values| {
            values
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default();
    paths
        .iter()
        .filter(|path| {
            database_schema_checkpoint_path(path)
                || patterns
                    .iter()
                    .any(|pattern| path_matches_risk_pattern(path, pattern))
        })
        .cloned()
        .collect()
}

fn workorder_requires_worktree_edit(kind: &str) -> bool {
    matches!(kind, "maintenance_fix" | "test_repair")
}

fn workorder_is_security_review(kind: &str) -> bool {
    matches!(
        kind,
        "security_scan" | "threat_model" | "attack_path_analysis" | "security_review"
    )
}

fn ensure_autonomy_allows_dispatch(
    target_id: &str,
    workorder: &Value,
    autonomy: &Value,
) -> Result<()> {
    let kind = workorder
        .get("kind")
        .and_then(Value::as_str)
        .context("workorder.kind is missing")?;
    if !autonomy
        .get("can_dispatch_workers")
        .and_then(Value::as_bool)
        .unwrap_or(false)
    {
        bail!("target {target_id} autonomy policy does not allow worker dispatch");
    }
    if workorder_requires_worktree_edit(kind)
        && !autonomy
            .get("can_edit_worktree")
            .and_then(Value::as_bool)
            .unwrap_or(false)
    {
        bail!(
            "target {target_id} autonomy policy does not allow worktree edits for workorder kind {kind}"
        );
    }
    Ok(())
}

fn command_success(root: &Path, args: &[&str]) -> bool {
    Command::new("git")
        .arg("-C")
        .arg(root)
        .args(args)
        .status()
        .map(|status| status.success())
        .unwrap_or(false)
}

fn run_required_tests(worktree_path: &Path, policy: &Value, dry_run: bool) -> Result<Value> {
    let tests = policy
        .get("required_tests")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    if tests.is_empty() {
        return Ok(json!({"status": "skipped", "reason": "no_required_tests"}));
    }
    let mut results = Vec::new();
    for test in tests {
        let command = test
            .as_str()
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .context("integration_policy.required_tests items must be non-empty strings")?;
        if dry_run {
            results.push(json!({"command": command, "status": "planned"}));
            continue;
        }
        let output = Command::new("sh")
            .arg("-lc")
            .arg(command)
            .current_dir(worktree_path)
            .output()
            .with_context(|| format!("failed to run required test command: {command}"))?;
        let stdout = String::from_utf8_lossy(&output.stdout).trim().to_owned();
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_owned();
        let status = output.status.code().unwrap_or(-1);
        let passed = output.status.success();
        results.push(json!({
            "command": command,
            "status": status,
            "passed": passed,
            "stdout": stdout,
            "stderr": stderr,
        }));
        if !passed {
            return Ok(json!({
                "status": "failed",
                "failed_command": command,
                "results": results,
            }));
        }
    }
    Ok(json!({"status": "passed", "results": results}))
}

fn block_integration(reason: &str, details: Value) -> Value {
    json!({
        "status": "blocked",
        "reason": reason,
        "details": details,
    })
}

fn policy_bool(policy: &Value, key: &str, default: bool) -> bool {
    policy.get(key).and_then(Value::as_bool).unwrap_or(default)
}

fn policy_str<'a>(policy: &'a Value, key: &str, default: &'a str) -> &'a str {
    policy.get(key).and_then(Value::as_str).unwrap_or(default)
}

#[derive(Debug, Clone)]
struct GitStatusEntry {
    path: String,
    untracked: bool,
}

fn git_status_entries(root: &Path) -> Result<Vec<GitStatusEntry>> {
    let output = git_required(
        root,
        &["status", "--porcelain=v1", "-uall"],
        "failed to inspect changed paths",
    )?;
    let mut entries = Vec::new();
    for line in output.lines() {
        let Some((status, path)) = parse_git_status_line(line) else {
            continue;
        };
        if path.is_empty() {
            continue;
        }
        let normalized = path.split(" -> ").last().unwrap_or(path).trim().to_owned();
        entries.push(GitStatusEntry {
            path: normalized,
            untracked: status == "??",
        });
    }
    entries.sort_by(|left, right| left.path.cmp(&right.path));
    entries.dedup_by(|left, right| left.path == right.path);
    Ok(entries)
}

fn git_required_owned(root: &Path, args: &[String], context: &str) -> Result<String> {
    let output = Command::new("git")
        .arg("-C")
        .arg(root)
        .args(args)
        .output()
        .with_context(|| format!("failed to run git for {context}"))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_owned();
        let stdout = String::from_utf8_lossy(&output.stdout).trim().to_owned();
        let message = if stderr.is_empty() { stdout } else { stderr };
        bail!("{context}: {message}");
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_owned())
}

fn path_has_segment(path: &str, segment: &str) -> bool {
    path.split('/')
        .any(|part| part.eq_ignore_ascii_case(segment))
}

fn secret_checkpoint_path(path: &str) -> bool {
    let lower = path.to_ascii_lowercase();
    let name = lower.rsplit('/').next().unwrap_or(&lower);
    lower == ".env"
        || lower.ends_with("/.env")
        || lower.contains("/.env.")
        || path_has_segment(&lower, "secrets")
        || name == "id_rsa"
        || name == "id_ed25519"
        || name.ends_with(".pem")
        || name.ends_with(".p12")
        || name.ends_with(".pfx")
        || name.ends_with(".key")
}

fn large_checkpoint_path(repo_path: &Path, path: &str, max_file_bytes: u64) -> bool {
    let full_path = repo_path.join(path);
    let Ok(metadata) = fs::metadata(full_path) else {
        return false;
    };
    metadata.is_file() && metadata.len() > max_file_bytes
}

fn paths_overlap(left: &str, right: &str) -> bool {
    left == right
        || left
            .strip_prefix(right)
            .is_some_and(|suffix| suffix.starts_with('/'))
        || right
            .strip_prefix(left)
            .is_some_and(|suffix| suffix.starts_with('/'))
}

fn overlapping_paths(left: &[String], right: &[String]) -> Vec<String> {
    left.iter()
        .filter(|left_path| {
            right
                .iter()
                .any(|right_path| paths_overlap(left_path, right_path))
        })
        .cloned()
        .collect()
}

fn canonical_changed_paths(repo_path: &Path, include_untracked: bool) -> Result<Vec<String>> {
    let paths = git_status_entries(repo_path)?
        .into_iter()
        .filter(|entry| include_untracked || !entry.untracked)
        .map(|entry| entry.path)
        .collect();
    Ok(paths)
}

fn checkpoint_bucket_for_path(path: &str, high_risk: bool, high_risk_policy: &str) -> String {
    let lower = path.to_ascii_lowercase();
    if high_risk && high_risk_policy == "commit_separately" {
        return "high-risk-local".to_owned();
    }
    if lower.starts_with("reports/") {
        "reports".to_owned()
    } else if lower.starts_with("reference/") {
        "reference-content".to_owned()
    } else if lower.starts_with("tests/") {
        "tests".to_owned()
    } else if lower.starts_with("client/") {
        "frontend".to_owned()
    } else if lower.starts_with("container/") {
        "runtime".to_owned()
    } else if lower.starts_with("docs/")
        || lower.starts_with("specs/")
        || lower.starts_with("tasks/")
        || lower == "readme.md"
    {
        "docs".to_owned()
    } else if lower.starts_with("scripts/") {
        "scripts".to_owned()
    } else if lower.starts_with("mobile/") {
        "mobile".to_owned()
    } else {
        "misc".to_owned()
    }
}

fn checkpoint_message(bucket: &str, workorder_id: &str) -> String {
    match bucket {
        "reports" => format!("chore(reports): checkpoint local reports before {workorder_id}"),
        "reference-content" => {
            format!("docs(reference): checkpoint local reference content before {workorder_id}")
        }
        "tests" => format!("test: checkpoint local test changes before {workorder_id}"),
        "frontend" => {
            format!("chore(client): checkpoint local frontend changes before {workorder_id}")
        }
        "runtime" => {
            format!("chore(runtime): checkpoint local runtime changes before {workorder_id}")
        }
        "docs" => format!("docs: checkpoint local documentation before {workorder_id}"),
        "scripts" => format!("chore(scripts): checkpoint local scripts before {workorder_id}"),
        "mobile" => format!("chore(mobile): checkpoint local mobile changes before {workorder_id}"),
        "high-risk-local" => {
            format!("chore(checkpoint): preserve high-risk local changes before {workorder_id}")
        }
        _ => format!("chore(checkpoint): preserve local changes before {workorder_id}"),
    }
}

fn stage_paths_for_checkpoint(repo_path: &Path, paths: &[String]) -> Result<()> {
    if paths.is_empty() {
        return Ok(());
    }
    let mut args = vec!["add".to_owned(), "--all".to_owned(), "--".to_owned()];
    args.extend(paths.iter().cloned());
    git_required_owned(
        repo_path,
        &args,
        "failed to stage canonical checkpoint paths",
    )?;
    Ok(())
}

fn staged_paths_for(repo_path: &Path, paths: &[String]) -> Result<Vec<String>> {
    if paths.is_empty() {
        return Ok(Vec::new());
    }
    let mut args = vec![
        "diff".to_owned(),
        "--cached".to_owned(),
        "--name-only".to_owned(),
        "--".to_owned(),
    ];
    args.extend(paths.iter().cloned());
    let output = git_required_owned(
        repo_path,
        &args,
        "failed to inspect staged canonical checkpoint paths",
    )?;
    Ok(output
        .lines()
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned)
        .collect())
}

fn commit_checkpoint_paths(
    repo_path: &Path,
    bucket: &str,
    paths: &[String],
    workorder_id: &str,
) -> Result<Value> {
    stage_paths_for_checkpoint(repo_path, paths)?;
    let staged_paths = staged_paths_for(repo_path, paths)?;
    if staged_paths.is_empty() {
        return Ok(json!({
            "status": "skipped",
            "bucket": bucket,
            "reason": "no_staged_changes",
            "paths": paths,
        }));
    }
    let message = checkpoint_message(bucket, workorder_id);
    let before = git_required(
        repo_path,
        &["rev-parse", "HEAD"],
        "failed to read canonical HEAD before checkpoint bucket",
    )?;
    let mut args = vec![
        "commit".to_owned(),
        "-m".to_owned(),
        message.clone(),
        "--only".to_owned(),
        "--".to_owned(),
    ];
    args.extend(paths.iter().cloned());
    git_required_owned(
        repo_path,
        &args,
        "failed to commit canonical checkpoint bucket",
    )?;
    let after = git_required(
        repo_path,
        &["rev-parse", "HEAD"],
        "failed to read canonical HEAD after checkpoint bucket",
    )?;
    Ok(json!({
        "status": "committed",
        "bucket": bucket,
        "message": message,
        "paths": staged_paths,
        "from": before,
        "to": after,
    }))
}

fn checkpoint_canonical_repo(
    repo_path: &Path,
    workorder_id: &str,
    policy: &Value,
    dry_run: bool,
) -> Result<Value> {
    let repo_git = inspect_git_state(repo_path);
    let repo_dirty = repo_git
        .get("dirty")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    if !repo_dirty {
        return Ok(json!({"status": "clean", "git": repo_git}));
    }

    let dirty_policy = policy_str(policy, "canonical_dirty_policy", "checkpoint");
    match dirty_policy {
        "block" => return Ok(block_integration("canonical_repo_dirty", repo_git)),
        "allow" => {
            return Ok(json!({
                "status": "allowed_dirty",
                "policy": dirty_policy,
                "git": repo_git,
            }))
        }
        "checkpoint" => {}
        value => {
            return Ok(block_integration(
                "unsupported_canonical_dirty_policy",
                json!({"policy": value, "supported": ["block", "checkpoint", "allow"]}),
            ))
        }
    }

    if !policy_bool(policy, "canonical_auto_commit", true) {
        return Ok(block_integration(
            "canonical_repo_dirty_auto_commit_disabled",
            repo_git,
        ));
    }

    let include_untracked = policy_bool(policy, "canonical_checkpoint_include_untracked", true);
    let changed_paths = canonical_changed_paths(repo_path, include_untracked)?;
    let checkpoint_mode = policy_str(policy, "canonical_checkpoint_mode", "classify_and_commit");
    let unknown_policy = policy_str(policy, "canonical_checkpoint_unknown_policy", "commit_misc");
    let high_risk_policy = policy_str(
        policy,
        "canonical_checkpoint_high_risk_policy",
        "commit_separately",
    );
    let secret_policy = policy_str(policy, "canonical_checkpoint_secret_policy", "needs_user");
    let large_file_policy = policy_str(
        policy,
        "canonical_checkpoint_large_file_policy",
        "needs_user",
    );
    let max_file_bytes = policy
        .get("canonical_checkpoint_max_file_bytes")
        .and_then(Value::as_i64)
        .unwrap_or(10_485_760)
        .max(1) as u64;
    let max_files_per_commit = policy
        .get("canonical_checkpoint_max_files_per_commit")
        .and_then(Value::as_i64)
        .unwrap_or(50)
        .max(1) as usize;
    let secret_paths: Vec<String> = changed_paths
        .iter()
        .filter(|path| secret_checkpoint_path(path))
        .cloned()
        .collect();
    if !secret_paths.is_empty() && secret_policy == "needs_user" {
        return Ok(block_integration(
            "canonical_checkpoint_secret_paths",
            json!({
                "paths": secret_paths,
                "policy": secret_policy,
                "git": repo_git,
            }),
        ));
    }
    let large_paths: Vec<String> = changed_paths
        .iter()
        .filter(|path| large_checkpoint_path(repo_path, path, max_file_bytes))
        .cloned()
        .collect();
    if !large_paths.is_empty() && large_file_policy == "needs_user" {
        return Ok(block_integration(
            "canonical_checkpoint_large_files",
            json!({
                "paths": large_paths,
                "policy": large_file_policy,
                "max_file_bytes": max_file_bytes,
                "git": repo_git,
            }),
        ));
    }
    if checkpoint_mode != "classify_and_commit" {
        return Ok(block_integration(
            "unsupported_canonical_checkpoint_mode",
            json!({
                "mode": checkpoint_mode,
                "supported": ["classify_and_commit"],
            }),
        ));
    }
    if unknown_policy != "commit_misc" {
        return Ok(block_integration(
            "unsupported_canonical_checkpoint_unknown_policy",
            json!({
                "policy": unknown_policy,
                "supported": ["commit_misc"],
            }),
        ));
    }

    let high_risk_paths = high_risk_changed_paths(&changed_paths, policy);
    let high_risk_set: BTreeSet<String> = high_risk_paths.iter().cloned().collect();
    let mut buckets: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for path in &changed_paths {
        let high_risk = high_risk_set.contains(path);
        let bucket = checkpoint_bucket_for_path(path, high_risk, high_risk_policy);
        buckets.entry(bucket).or_default().push(path.clone());
    }
    let bucket_preview: Vec<Value> = buckets
        .iter()
        .map(|(bucket, paths)| {
            json!({
                "bucket": bucket,
                "paths": paths,
            })
        })
        .collect();
    if dry_run {
        return Ok(json!({
            "status": "planned",
            "action": "canonical_checkpoint_classify_and_commit",
            "mode": checkpoint_mode,
            "include_untracked": include_untracked,
            "changed_paths": changed_paths,
            "high_risk_paths": high_risk_paths,
            "buckets": bucket_preview,
            "git": repo_git,
        }));
    }

    let before_head = git_required(
        repo_path,
        &["rev-parse", "HEAD"],
        "failed to read canonical HEAD before checkpoint",
    )?;
    if changed_paths.is_empty() {
        return Ok(block_integration(
            "canonical_checkpoint_no_changed_paths",
            json!({
                "include_untracked": include_untracked,
                "git": repo_git,
            }),
        ));
    }
    let mut commits = Vec::new();
    for (bucket, paths) in buckets {
        for chunk in paths.chunks(max_files_per_commit) {
            let chunk_paths: Vec<String> = chunk.to_vec();
            let commit = commit_checkpoint_paths(repo_path, &bucket, &chunk_paths, workorder_id)?;
            commits.push(commit);
        }
    }
    let committed_count = commits
        .iter()
        .filter(|commit| commit.get("status").and_then(Value::as_str) == Some("committed"))
        .count();
    if committed_count == 0 {
        return Ok(block_integration(
            "canonical_checkpoint_no_commits",
            json!({
                "include_untracked": include_untracked,
                "changed_paths": changed_paths,
                "commits": commits,
                "git": repo_git,
            }),
        ));
    }
    let after_head = git_required(
        repo_path,
        &["rev-parse", "HEAD"],
        "failed to read canonical HEAD after checkpoint",
    )?;
    Ok(json!({
        "status": "checkpointed",
        "action": "canonical_checkpoint_classify_and_commit",
        "mode": checkpoint_mode,
        "include_untracked": include_untracked,
        "changed_paths": changed_paths,
        "high_risk_paths": high_risk_paths,
        "buckets": bucket_preview,
        "commits": commits,
        "from": before_head,
        "to": after_head,
    }))
}

fn shared_canonical_checkpoint(
    repo_path: &Path,
    workorder_id: &str,
    policy: &Value,
    dry_run: bool,
    shared_checkpoint: &mut Option<Value>,
    worker_changed_paths: &[String],
) -> Result<Value> {
    if let Some(checkpoint) = shared_checkpoint.as_ref() {
        let mut reused = checkpoint.clone();
        if let Some(object) = reused.as_object_mut() {
            object.insert("reused".to_owned(), json!(true));
            object.insert("reused_for_workorder_id".to_owned(), json!(workorder_id));
        }
        return Ok(reused);
    }
    let mut checkpoint = checkpoint_canonical_repo(repo_path, workorder_id, policy, dry_run)?;
    if checkpoint.get("status").and_then(Value::as_str) == Some("blocked")
        && matches!(
            checkpoint.get("reason").and_then(Value::as_str),
            Some("canonical_checkpoint_secret_paths" | "canonical_checkpoint_large_files")
        )
        && !worker_changed_paths.is_empty()
    {
        let include_untracked = policy_bool(policy, "canonical_checkpoint_include_untracked", true);
        let canonical_paths = canonical_changed_paths(repo_path, include_untracked)?;
        let overlaps = overlapping_paths(&canonical_paths, worker_changed_paths);
        if overlaps.is_empty() {
            return Ok(json!({
                "status": "deferred_dirty_non_overlapping",
                "action": "skip_canonical_checkpoint_for_independent_worker_diff",
                "workorder_id": workorder_id,
                "reused": false,
                "blocked_reason": checkpoint.get("reason").cloned().unwrap_or(Value::Null),
                "blocked_details": checkpoint.get("details").cloned().unwrap_or(Value::Null),
                "changed_paths": canonical_paths,
                "worker_changed_paths": worker_changed_paths,
                "include_untracked": include_untracked,
                "git": inspect_git_state(repo_path),
            }));
        }
        if let Some(object) = checkpoint.as_object_mut() {
            object.insert("overlapping_paths".to_owned(), json!(overlaps));
            object.insert(
                "worker_changed_paths".to_owned(),
                json!(worker_changed_paths),
            );
        }
    }
    if let Some(object) = checkpoint.as_object_mut() {
        object.insert("workorder_id".to_owned(), json!(workorder_id));
        object.insert("reused".to_owned(), json!(false));
    }
    if checkpoint.get("status").and_then(Value::as_str) != Some("blocked") {
        *shared_checkpoint = Some(checkpoint.clone());
    }
    Ok(checkpoint)
}

fn rebase_worktree_onto(
    worktree_path: &Path,
    repo_head: &str,
    policy: &Value,
    dry_run: bool,
) -> Result<Value> {
    let worktree_head = git_required(
        worktree_path,
        &["rev-parse", "HEAD"],
        "failed to read worker worktree HEAD before sync",
    )?;
    if worktree_head == repo_head {
        return Ok(json!({
            "status": "current",
            "worktree_head": worktree_head,
            "repo_head": repo_head,
        }));
    }
    if command_success(
        worktree_path,
        &["merge-base", "--is-ancestor", repo_head, &worktree_head],
    ) {
        return Ok(json!({
            "status": "already_contains_canonical",
            "worktree_head": worktree_head,
            "repo_head": repo_head,
        }));
    }

    let sync_mode = policy_str(policy, "worktree_sync", "rebase_onto_canonical");
    if command_success(
        worktree_path,
        &["merge-base", "--is-ancestor", &worktree_head, repo_head],
    ) {
        if dry_run {
            return Ok(json!({
                "status": "planned",
                "action": "checkout_canonical_head",
                "from": worktree_head,
                "to": repo_head,
            }));
        }
        git_required(
            worktree_path,
            &["checkout", "--detach", repo_head],
            "failed to sync worker worktree to canonical HEAD",
        )?;
        return Ok(json!({
            "status": "synced_to_canonical",
            "action": "checkout_canonical_head",
            "from": worktree_head,
            "to": repo_head,
        }));
    }

    if sync_mode != "rebase_onto_canonical" {
        return Ok(block_integration(
            "not_fast_forward",
            json!({
                "repo_head": repo_head,
                "worktree_head": worktree_head,
                "worktree_sync": sync_mode,
            }),
        ));
    }
    if dry_run {
        return Ok(json!({
            "status": "planned",
            "action": "rebase_onto_canonical",
            "from": worktree_head,
            "onto": repo_head,
        }));
    }

    let output = Command::new("git")
        .arg("-C")
        .arg(worktree_path)
        .args(["rebase", repo_head])
        .output()
        .with_context(|| {
            format!(
                "failed to run git rebase in {}",
                display_path(worktree_path)
            )
        })?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_owned();
        let stdout = String::from_utf8_lossy(&output.stdout).trim().to_owned();
        let _ = Command::new("git")
            .arg("-C")
            .arg(worktree_path)
            .args(["rebase", "--abort"])
            .status();
        return Ok(block_integration(
            "worktree_rebase_failed",
            json!({
                "from": worktree_head,
                "onto": repo_head,
                "stdout": stdout,
                "stderr": stderr,
            }),
        ));
    }
    let rebased_head = git_required(
        worktree_path,
        &["rev-parse", "HEAD"],
        "failed to read worker worktree HEAD after rebase",
    )?;
    Ok(json!({
        "status": "rebased",
        "action": "rebase_onto_canonical",
        "from": worktree_head,
        "onto": repo_head,
        "to": rebased_head,
    }))
}

fn parallel_read_only_workorder_kind(kind: &str) -> bool {
    matches!(
        kind,
        "repo_discovery"
            | "repo_diagnostics"
            | "log_analysis"
            | "incident_analysis"
            | "code_review"
            | "security_scan"
            | "threat_model"
            | "attack_path_analysis"
            | "security_review"
            | "release_readiness"
            | "deploy_plan"
            | "update_check"
    )
}

fn active_workorder_blocks_candidate(
    active_kind: &str,
    active_status: &str,
    candidate_kind: &str,
    policy: &Value,
) -> bool {
    if active_status == "needs_user" {
        return false;
    }
    if workorder_requires_worktree_edit(active_kind)
        && workorder_requires_worktree_edit(candidate_kind)
    {
        return false;
    }
    if parallel_read_only_workorder_kind(active_kind)
        && workorder_requires_worktree_edit(candidate_kind)
    {
        return false;
    }
    if workorder_requires_worktree_edit(active_kind)
        && parallel_read_only_workorder_kind(candidate_kind)
    {
        return false;
    }
    let allow_parallel_read_only = policy
        .get("allow_parallel_read_only")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    if allow_parallel_read_only
        && parallel_read_only_workorder_kind(active_kind)
        && parallel_read_only_workorder_kind(candidate_kind)
    {
        return false;
    }
    true
}

fn active_blocking_workorder(
    conn: &Connection,
    target_id: &str,
    exclude_workorder_id: Option<&str>,
    candidate_kind: &str,
) -> Result<Option<Value>> {
    let policy = discovery_policy(conn, target_id)?;
    let mut statement = conn.prepare(
        "SELECT id, kind, title, status FROM workorders
         WHERE target_id = ?1
           AND status IN ('ready_for_worker', 'handoff_ready', 'handoff_started', 'needs_user')
         ORDER BY created_at, id",
    )?;
    let rows = statement.query_map(params![target_id], |row| {
        Ok((
            row.get::<_, String>(0)?,
            row.get::<_, String>(1)?,
            row.get::<_, String>(2)?,
            row.get::<_, String>(3)?,
        ))
    })?;
    for row in rows {
        let (workorder_id, kind, title, status) = row?;
        if exclude_workorder_id == Some(workorder_id.as_str()) {
            continue;
        }
        if !active_workorder_blocks_candidate(&kind, &status, candidate_kind, &policy) {
            continue;
        }
        return Ok(Some(json!({
            "target_id": target_id,
            "workorder_id": workorder_id,
            "workorder_status": status,
            "kind": kind,
            "title": title,
        })));
    }
    Ok(None)
}

fn first_ready_workorder(conn: &Connection, target_id: &str) -> Result<Option<Value>> {
    conn.query_row(
        "SELECT id, target_id, kind, status, title, payload_json, created_at, updated_at
         FROM workorders
         WHERE target_id = ?1 AND status = 'ready_for_worker'
         ORDER BY
           CASE kind
             WHEN 'maintenance_fix' THEN 0
             WHEN 'test_repair' THEN 1
             WHEN 'code_review' THEN 2
             WHEN 'security_review' THEN 3
             WHEN 'security_scan' THEN 4
             WHEN 'threat_model' THEN 5
             WHEN 'repo_discovery' THEN 6
             ELSE 7
           END,
           created_at,
           id
         LIMIT 1",
        params![target_id],
        |row| {
            let payload_text: String = row.get(5)?;
            let payload: Value = serde_json::from_str(&payload_text).unwrap_or_else(|_| json!({}));
            Ok(json!({
                "id": row.get::<_, String>(0)?,
                "target_id": row.get::<_, String>(1)?,
                "kind": row.get::<_, String>(2)?,
                "workorder_status": row.get::<_, String>(3)?,
                "title": row.get::<_, String>(4)?,
                "payload": payload,
                "created_at": row.get::<_, String>(6)?,
                "updated_at": row.get::<_, String>(7)?,
            }))
        },
    )
    .optional()
    .context("failed to query ready workorder")
}

fn handoff_pending_for_workorder(
    conn: &Connection,
    target_id: &str,
    workorder: &Value,
) -> Result<Option<Value>> {
    if workorder.get("workorder_status").and_then(Value::as_str) != Some("handoff_ready") {
        return Ok(None);
    }
    let workorder_id = workorder
        .get("workorder_id")
        .and_then(Value::as_str)
        .context("handoff workorder id is missing")?;
    let mut statement = conn.prepare(
        "SELECT id, status, command_json, created_at, updated_at
         FROM runner_runs
         WHERE target_id = ?1 AND workorder_id = ?2 AND status = 'handoff_ready'
         ORDER BY id DESC LIMIT 1",
    )?;
    statement
        .query_row(params![target_id, workorder_id], |row| {
            let command_text: String = row.get(2)?;
            let command: Value =
                serde_json::from_str(&command_text).unwrap_or_else(|_| json!({}));
            Ok(json!({
                "status": "handoff_pending",
                "target_id": target_id,
                "workorder_id": workorder_id,
                "runner_id": row.get::<_, i64>(0)?,
                "runner_status": row.get::<_, String>(1)?,
                "kind": command.pointer("/workorder/kind").and_then(Value::as_str),
                "worker_id": command.pointer("/worker/id").and_then(Value::as_str),
                "thread_action": command.pointer("/worker_thread_session/action").and_then(Value::as_str),
                "existing_thread_id": command.pointer("/worker_thread_session/thread_id").and_then(Value::as_str),
                "working_directory": command.get("working_directory").and_then(Value::as_str),
                "package": command.get("package").cloned().unwrap_or_else(|| json!({})),
                "handoff": command.get("handoff").cloned().unwrap_or_else(|| json!({})),
                "created_at": row.get::<_, String>(3)?,
                "updated_at": row.get::<_, String>(4)?,
            }))
        })
        .optional()
        .context("failed to query pending handoff runner")
}

fn first_handoff_pending_runner(conn: &Connection, target_id: &str) -> Result<Option<Value>> {
    let mut runners = handoff_pending_runners(conn, target_id, Some(1))?;
    Ok(runners.pop())
}

fn handoff_pending_runners(
    conn: &Connection,
    target_id: &str,
    limit: Option<usize>,
) -> Result<Vec<Value>> {
    let mut statement = conn.prepare(
        "SELECT id, workorder_id, status, command_json, created_at, updated_at
         FROM runner_runs
         WHERE target_id = ?1 AND status = 'handoff_ready'
         ORDER BY id",
    )?;
    let rows = statement.query_map(params![target_id], |row| {
            let command_text: String = row.get(3)?;
            let command: Value =
                serde_json::from_str(&command_text).unwrap_or_else(|_| json!({}));
            Ok(json!({
                "status": "handoff_pending",
                "target_id": target_id,
                "workorder_id": row.get::<_, String>(1)?,
                "runner_id": row.get::<_, i64>(0)?,
                "runner_status": row.get::<_, String>(2)?,
                "kind": command.pointer("/workorder/kind").and_then(Value::as_str),
                "worker_id": command.pointer("/worker/id").and_then(Value::as_str),
                "thread_action": command.pointer("/worker_thread_session/action").and_then(Value::as_str),
                "existing_thread_id": command.pointer("/worker_thread_session/thread_id").and_then(Value::as_str),
                "working_directory": command.get("working_directory").and_then(Value::as_str),
                "package": command.get("package").cloned().unwrap_or_else(|| json!({})),
                "handoff": command.get("handoff").cloned().unwrap_or_else(|| json!({})),
                "created_at": row.get::<_, String>(4)?,
                "updated_at": row.get::<_, String>(5)?,
            }))
        })?;
    let mut runners = Vec::new();
    let limit = limit.unwrap_or(usize::MAX);
    for row in rows {
        if runners.len() >= limit {
            break;
        }
        runners.push(row?);
    }
    Ok(runners)
}

fn open_repo_discovery_workorders(conn: &Connection, target_id: &str) -> Result<Vec<Value>> {
    let mut statement = conn.prepare(
        "SELECT id, kind, status, title, payload_json, created_at
         FROM workorders
         WHERE target_id = ?1
           AND kind = 'repo_discovery'
           AND status IN ('queued', 'ready_for_worker', 'handoff_ready', 'handoff_started')
         ORDER BY created_at, id",
    )?;
    let rows = statement.query_map(params![target_id], |row| {
        let payload_text: String = row.get(4)?;
        let payload: Value = serde_json::from_str(&payload_text).unwrap_or_else(|_| json!({}));
        Ok(json!({
            "id": row.get::<_, String>(0)?,
            "kind": row.get::<_, String>(1)?,
            "workorder_status": row.get::<_, String>(2)?,
            "title": row.get::<_, String>(3)?,
            "payload": payload,
            "created_at": row.get::<_, String>(5)?,
        }))
    })?;
    let mut out = Vec::new();
    for row in rows {
        out.push(row?);
    }
    Ok(out)
}

fn discovery_scope_states(
    conn: &Connection,
    target_id: &str,
) -> Result<BTreeMap<String, DiscoveryScopeState>> {
    let mut statement = conn.prepare(
        "SELECT scope_id, status, last_scan_head, suggested_action
         FROM scope_states
         WHERE target_id = ?1",
    )?;
    let rows = statement.query_map(params![target_id], |row| {
        Ok((
            row.get::<_, String>(0)?,
            DiscoveryScopeState {
                status: row.get::<_, String>(1)?,
                last_scan_head: row.get::<_, Option<String>>(2)?,
                suggested_action: row.get::<_, Option<String>>(3)?,
            },
        ))
    })?;
    let mut states = BTreeMap::new();
    for row in rows {
        let (scope_id, state) = row?;
        states.insert(scope_id, state);
    }
    Ok(states)
}

fn discovery_shards(policy: &Value) -> Vec<String> {
    policy
        .get("shards")
        .and_then(Value::as_array)
        .map(|values| {
            values
                .iter()
                .filter_map(Value::as_str)
                .map(str::trim)
                .filter(|value| !value.is_empty())
                .map(str::to_owned)
                .collect::<Vec<_>>()
        })
        .filter(|values| !values.is_empty())
        .unwrap_or_else(default_discovery_shards)
}

fn discovery_scope_definition(policy: &Value, scope_id: &str) -> Value {
    policy
        .get("scopes")
        .and_then(Value::as_array)
        .and_then(|scopes| {
            scopes
                .iter()
                .find(|scope| scope.get("id").and_then(Value::as_str) == Some(scope_id))
                .cloned()
        })
        .unwrap_or_else(|| {
            json!({
                "id": scope_id,
                "title": discovery_title(scope_id),
                "kind": "repo_discovery",
                "paths": [],
                "tests": [],
                "risk": "medium",
                "thread_reuse": "per_scope",
                "scan_policy": "fallback_shard",
                "enabled": true,
            })
        })
}

fn discovery_scope_skip(
    policy: &Value,
    scope_id: &str,
    scope_definition: &Value,
    scope_states: &BTreeMap<String, DiscoveryScopeState>,
    current_head: Option<&str>,
) -> Option<Value> {
    if policy
        .get("rescan_quiet_same_head")
        .and_then(Value::as_bool)
        .unwrap_or(false)
    {
        return None;
    }
    let scan_policy = scope_definition
        .get("scan_policy")
        .and_then(Value::as_str)
        .unwrap_or("diff_or_periodic");
    if scan_policy.eq_ignore_ascii_case("always") {
        return None;
    }
    let current_head = current_head?;
    let scope_state = scope_states.get(scope_id)?;
    let last_scan_head = scope_state
        .last_scan_head
        .as_deref()
        .map(str::trim)
        .filter(|value| !value.is_empty())?;
    if scope_state.status == "quiet" && last_scan_head == current_head {
        return Some(json!({
            "scope": scope_id,
            "reason": "quiet_at_current_head",
            "scope_status": scope_state.status.as_str(),
            "suggested_action": scope_state.suggested_action.as_deref(),
            "last_scan_head": last_scan_head,
            "current_head": current_head,
            "scan_policy": scan_policy,
        }));
    }
    None
}

fn select_next_discovery_scopes(
    policy: &Value,
    open: &[Value],
    scope_states: &BTreeMap<String, DiscoveryScopeState>,
    current_head: Option<&str>,
    limit: usize,
) -> DiscoveryScopeSelection {
    if limit == 0 {
        return DiscoveryScopeSelection::default();
    }
    let mut unavailable_scopes: BTreeSet<String> = open
        .iter()
        .filter_map(|workorder| workorder.pointer("/payload/scope").and_then(Value::as_str))
        .map(str::to_owned)
        .collect();
    let mut selected = Vec::new();
    let mut skipped_scopes = Vec::new();
    for scope in discovery_shards(policy) {
        if unavailable_scopes.contains(&scope) {
            continue;
        }
        let scope_definition = discovery_scope_definition(policy, &scope);
        if let Some(skip) = discovery_scope_skip(
            policy,
            &scope,
            &scope_definition,
            scope_states,
            current_head,
        ) {
            unavailable_scopes.insert(scope);
            skipped_scopes.push(skip);
            continue;
        }
        unavailable_scopes.insert(scope.clone());
        selected.push(scope);
        if selected.len() >= limit {
            break;
        }
    }
    DiscoveryScopeSelection {
        scopes: selected,
        skipped_scopes,
        current_head: current_head.map(str::to_owned),
    }
}

fn discovery_title(scope: &str) -> String {
    if scope == "repository-map" {
        "Inspect target repository".to_owned()
    } else {
        format!("Inspect target repository: {scope}")
    }
}

fn worker_allows_kind(worker: &Value, kind: &str) -> bool {
    worker
        .get("allowed_workorder_kinds")
        .and_then(Value::as_array)
        .map(|allowed| {
            allowed
                .iter()
                .filter_map(Value::as_str)
                .any(|allowed_kind| allowed_kind == kind)
        })
        .unwrap_or(false)
}

fn worker_id(worker: &Value) -> &str {
    worker
        .get("id")
        .and_then(Value::as_str)
        .unwrap_or("unknown")
}

fn worker_kind(worker: &Value) -> &str {
    worker
        .get("kind")
        .and_then(Value::as_str)
        .unwrap_or("worker")
}

fn worker_sandbox(worker: &Value) -> &str {
    worker
        .get("sandbox")
        .and_then(Value::as_str)
        .unwrap_or("unknown")
}

fn worker_is_control_plane(worker: &Value) -> bool {
    worker_id(worker) == "control-plane"
        || worker_kind(worker) == "control-plane"
        || worker
            .pointer("/config/dispatch_role")
            .and_then(Value::as_str)
            == Some("orchestrator")
}

fn worker_is_dispatchable_for_kind(worker: &Value, kind: &str) -> bool {
    if worker_is_control_plane(worker) {
        return false;
    }
    if workorder_requires_worktree_edit(kind) && worker_sandbox(worker) == "read-only" {
        return false;
    }
    true
}

fn ensure_worker_dispatchable_for_kind(worker: &Value, kind: &str) -> Result<()> {
    let id = worker_id(worker);
    if worker_is_control_plane(worker) {
        bail!(
            "worker {id} is orchestration-only and cannot be dispatched for workorder kind {kind}"
        );
    }
    if workorder_requires_worktree_edit(kind) && worker_sandbox(worker) == "read-only" {
        bail!(
            "workorder kind {kind} requires worktree edit authority but worker {id} has sandbox=read-only"
        );
    }
    Ok(())
}

fn reuse_policy_for_workorder_kind(kind: &str) -> &'static str {
    match kind {
        "repo_discovery" => "per_scope",
        "maintenance_fix" | "test_repair" | "code_review" => "per_worker",
        "security_scan" | "threat_model" | "attack_path_analysis" | "security_review" => {
            "per_worker"
        }
        "log_analysis" | "incident_analysis" | "repo_diagnostics" => "per_worker",
        "release_readiness" | "deploy_plan" | "update_check" | "staging_deploy"
        | "production_deploy" | "push" | "publish" => "never",
        _ => "never",
    }
}

fn workorder_thread_scope(workorder: &Value, policy: &str) -> String {
    match policy {
        "per_scope" => workorder
            .pointer("/payload/scope")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .unwrap_or_else(|| {
                workorder
                    .get("kind")
                    .and_then(Value::as_str)
                    .unwrap_or("workorder")
            })
            .to_owned(),
        "per_worker" => "worker".to_owned(),
        "per_target" => "target".to_owned(),
        _ => "none".to_owned(),
    }
}

fn session_last_seen_head(command: &Value) -> Option<String> {
    command
        .pointer("/worktree/git/head")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned)
}

fn reserve_idle_worker_thread_session(
    conn: &Connection,
    target_id: &str,
    worker_id: &str,
    scope: &str,
    reuse_policy: &str,
    runner_id: i64,
) -> Result<Option<Value>> {
    let row: Option<Value> = conn
        .query_row(
            "SELECT id, thread_id, status, last_result_id, last_seen_head, updated_at
             FROM worker_thread_sessions
             WHERE target_id = ?1
               AND worker_id = ?2
               AND scope = ?3
               AND reuse_policy = ?4
               AND status = 'idle'
               AND current_runner_id IS NULL
             ORDER BY updated_at DESC, id DESC
             LIMIT 1",
            params![target_id, worker_id, scope, reuse_policy],
            |row| {
                Ok(json!({
                    "session_id": row.get::<_, i64>(0)?,
                    "thread_id": row.get::<_, String>(1)?,
                    "status": row.get::<_, String>(2)?,
                    "last_result_id": row.get::<_, Option<i64>>(3)?,
                    "last_seen_head": row.get::<_, Option<String>>(4)?,
                    "updated_at": row.get::<_, String>(5)?,
                }))
            },
        )
        .optional()?;
    let Some(session) = row else {
        return Ok(None);
    };
    let session_id = session
        .get("session_id")
        .and_then(Value::as_i64)
        .context("worker thread session id is missing")?;
    let now = now_iso();
    conn.execute(
        "UPDATE worker_thread_sessions
         SET status = 'reserved', current_runner_id = ?1, updated_at = ?2
         WHERE id = ?3",
        params![runner_id, now, session_id],
    )?;
    write_event(
        conn,
        "worker_thread_session_reserved",
        Some(target_id),
        None,
        &json!({
            "session_id": session_id,
            "runner_id": runner_id,
            "worker_id": worker_id,
            "scope": scope,
            "reuse_policy": reuse_policy,
            "thread_id": session.get("thread_id"),
        }),
    )?;
    Ok(Some(json!({
        "action": "reuse_existing_thread",
        "status": "reserved",
        "session_id": session_id,
        "thread_id": session.get("thread_id"),
        "worker_id": worker_id,
        "scope": scope,
        "reuse_policy": reuse_policy,
        "last_result_id": session.get("last_result_id"),
        "last_seen_head": session.get("last_seen_head"),
    })))
}

fn plan_worker_thread_handoff(
    conn: &Connection,
    target_id: &str,
    runner_id: i64,
    workorder: &Value,
    worker: &Option<Value>,
) -> Result<Value> {
    let Some(worker) = worker else {
        return Ok(json!({"action": "create_new_thread", "reuse_policy": "never"}));
    };
    let kind = workorder
        .get("kind")
        .and_then(Value::as_str)
        .context("workorder kind is missing")?;
    let policy = reuse_policy_for_workorder_kind(kind);
    if policy == "never" {
        return Ok(json!({
            "action": "create_new_thread",
            "reuse_policy": policy,
            "reason": "reuse_disabled_for_workorder_kind",
            "workorder_kind": kind,
        }));
    }
    let worker_id = worker_id(worker).to_owned();
    let scope = workorder_thread_scope(workorder, policy);
    if let Some(session) =
        reserve_idle_worker_thread_session(conn, target_id, &worker_id, &scope, policy, runner_id)?
    {
        return Ok(session);
    }
    Ok(json!({
        "action": "create_new_thread",
        "reuse_policy": policy,
        "worker_id": worker_id,
        "scope": scope,
        "reason": "no_idle_session",
    }))
}

fn iso_age_seconds(value: &str) -> Option<i64> {
    let parsed = DateTime::parse_from_rfc3339(value).ok()?;
    Some((Utc::now() - parsed.with_timezone(&Utc)).num_seconds())
}

fn command_base_head(command: &Value) -> Option<&str> {
    command
        .pointer("/worktree/base_head")
        .and_then(Value::as_str)
        .or_else(|| {
            command
                .pointer("/worktree/git/head")
                .and_then(Value::as_str)
        })
        .map(str::trim)
        .filter(|value| !value.is_empty())
}

fn recover_stale_handoff_ready_runners(
    conn: &Connection,
    target_id: &str,
    dry_run: bool,
) -> Result<Value> {
    let target = target_payload(conn, target_id)?;
    let repo_path = PathBuf::from(value_string(&target, "/repo_path", "target repo path")?);
    let current_git = inspect_git_state(&repo_path);
    let current_head = current_git
        .get("head")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned);
    let mut statement = conn.prepare(
        "SELECT id, workorder_id, command_json, updated_at
         FROM runner_runs
         WHERE target_id = ?1 AND status = 'handoff_ready'
         ORDER BY id",
    )?;
    let rows = statement.query_map(params![target_id], |row| {
        Ok((
            row.get::<_, i64>(0)?,
            row.get::<_, String>(1)?,
            row.get::<_, String>(2)?,
            row.get::<_, String>(3)?,
        ))
    })?;
    let mut recovered = Vec::new();
    for row in rows {
        let (runner_id, workorder_id, command_text, updated_at) = row?;
        let mut command: Value = serde_json::from_str(&command_text)
            .with_context(|| format!("runner {runner_id} command_json is invalid"))?;
        let runner_age_seconds = iso_age_seconds(&updated_at).unwrap_or(0);
        let base_head = command_base_head(&command).map(str::to_owned);
        let target_head_changed = match (base_head.as_deref(), current_head.as_deref()) {
            (Some(base), Some(current)) => base != current,
            _ => false,
        };
        let stale_by_age = runner_age_seconds >= STALE_HANDOFF_READY_SECONDS;
        if !target_head_changed && !stale_by_age {
            continue;
        }
        let reason = if target_head_changed {
            "target_head_changed"
        } else {
            "handoff_ready_stale"
        };
        let item = json!({
            "runner_id": runner_id,
            "workorder_id": workorder_id,
            "reason": reason,
            "age_seconds": runner_age_seconds,
            "base_head": base_head,
            "current_head": current_head.clone(),
        });
        if !dry_run {
            let now = now_iso();
            command["handoff"]["status"] = json!("stale_or_invalid");
            command["handoff"]["stale_reason"] = json!(reason);
            command["handoff"]["stale_at"] = json!(now);
            command["handoff"]["current_head"] = json!(current_head.clone());
            command["worker_thread_session"]["status"] = json!("idle");
            command["worker_thread_session"]["current_runner_id"] = Value::Null;
            conn.execute(
                "UPDATE runner_runs
                 SET status = 'stale_or_invalid', command_json = ?1, updated_at = ?2
                 WHERE target_id = ?3 AND id = ?4",
                params![serde_json::to_string(&command)?, now, target_id, runner_id],
            )?;
            conn.execute(
                "UPDATE workorders
                 SET status = 'ready_for_worker', updated_at = ?1
                 WHERE target_id = ?2 AND id = ?3 AND status = 'handoff_ready'",
                params![now, target_id, workorder_id],
            )?;
            conn.execute(
                "UPDATE worker_thread_sessions
                 SET status = 'idle', current_runner_id = NULL, updated_at = ?1
                 WHERE target_id = ?2 AND current_runner_id = ?3 AND status = 'reserved'",
                params![now, target_id, runner_id],
            )?;
            write_event(
                conn,
                "runner_handoff_recovered_as_stale",
                Some(target_id),
                Some(&workorder_id),
                &item,
            )?;
        }
        recovered.push(item);
    }
    Ok(json!({
        "status": if recovered.is_empty() { "noop" } else if dry_run { "planned" } else { "ok" },
        "target_id": target_id,
        "dry_run": dry_run,
        "stale_after_seconds": STALE_HANDOFF_READY_SECONDS,
        "current_git": current_git,
        "recovered_count": recovered.len(),
        "recovered": recovered,
    }))
}

fn recover_stale_ready_workorders(
    conn: &Connection,
    target_id: &str,
    dry_run: bool,
) -> Result<Value> {
    let target = target_payload(conn, target_id)?;
    let repo_path = PathBuf::from(value_string(&target, "/repo_path", "target repo path")?);
    let current_git = inspect_git_state(&repo_path);
    let current_head = current_git
        .get("head")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned);
    let mut statement = conn.prepare(
        "SELECT id, kind, status, title, payload_json, created_at, updated_at
         FROM workorders
         WHERE target_id = ?1 AND status IN ('queued', 'ready_for_worker')
         ORDER BY created_at, id",
    )?;
    let rows = statement.query_map(params![target_id], |row| {
        let payload_text: String = row.get(4)?;
        let payload: Value = serde_json::from_str(&payload_text).unwrap_or_else(|_| json!({}));
        Ok((
            row.get::<_, String>(0)?,
            row.get::<_, String>(1)?,
            row.get::<_, String>(2)?,
            row.get::<_, String>(3)?,
            payload,
            row.get::<_, String>(5)?,
            row.get::<_, String>(6)?,
        ))
    })?;
    let mut recovered = Vec::new();
    for row in rows {
        let (workorder_id, kind, status, title, payload, created_at, updated_at) = row?;
        let source_head = source_head_from_workorder_payload(&payload);
        let stale = match (source_head.as_deref(), current_head.as_deref()) {
            (Some(source), Some(current)) => source != current,
            _ => false,
        };
        if !stale {
            continue;
        }
        let item = json!({
            "workorder_id": workorder_id.clone(),
            "kind": kind,
            "title": title,
            "previous_status": status,
            "reason": "target_head_changed",
            "source_head": source_head,
            "current_head": current_head.clone(),
            "created_at": created_at,
            "updated_at": updated_at,
        });
        if !dry_run {
            let now = now_iso();
            conn.execute(
                "UPDATE workorders
                 SET status = 'stale_or_invalid', updated_at = ?1
                 WHERE target_id = ?2 AND id = ?3 AND status IN ('queued', 'ready_for_worker')",
                params![now, target_id, workorder_id],
            )?;
            write_event(
                conn,
                "workorder_recovered_as_stale",
                Some(target_id),
                Some(&workorder_id),
                &item,
            )?;
        }
        recovered.push(item);
    }
    Ok(json!({
        "status": if recovered.is_empty() { "noop" } else if dry_run { "planned" } else { "ok" },
        "target_id": target_id,
        "dry_run": dry_run,
        "current_git": current_git,
        "recovered_count": recovered.len(),
        "recovered": recovered,
    }))
}

fn mark_worker_thread_session_assigned(
    conn: &Connection,
    target_id: &str,
    runner_id: i64,
    thread_id: &str,
    command: &Value,
) -> Result<Option<Value>> {
    let Some(worker_id) = command.pointer("/worker/id").and_then(Value::as_str) else {
        return Ok(None);
    };
    let reuse_policy = command
        .pointer("/worker_thread_session/reuse_policy")
        .and_then(Value::as_str)
        .unwrap_or("never");
    if reuse_policy == "never" {
        return Ok(None);
    }
    let scope = command
        .pointer("/worker_thread_session/scope")
        .and_then(Value::as_str)
        .unwrap_or("worker");
    let now = now_iso();
    let last_seen_head = session_last_seen_head(command);
    if let Some(session_id) = command
        .pointer("/worker_thread_session/session_id")
        .and_then(Value::as_i64)
    {
        conn.execute(
            "UPDATE worker_thread_sessions
             SET status = 'assigned',
                 current_runner_id = ?1,
                 thread_id = ?2,
                 last_seen_head = COALESCE(?3, last_seen_head),
                 updated_at = ?4
             WHERE id = ?5",
            params![runner_id, thread_id, last_seen_head, now, session_id],
        )?;
        write_event(
            conn,
            "worker_thread_session_assigned",
            Some(target_id),
            None,
            &json!({"session_id": session_id, "runner_id": runner_id, "thread_id": thread_id}),
        )?;
        return Ok(Some(json!({
            "session_id": session_id,
            "status": "assigned",
            "action": "reuse_existing_thread",
            "thread_id": thread_id,
            "worker_id": worker_id,
            "scope": scope,
            "reuse_policy": reuse_policy,
        })));
    }
    conn.execute(
        "INSERT INTO worker_thread_sessions(
             target_id, worker_id, thread_id, scope, reuse_policy, status,
             current_runner_id, last_seen_head, created_at, updated_at
         )
         VALUES (?1, ?2, ?3, ?4, ?5, 'assigned', ?6, ?7, ?8, ?9)
         ON CONFLICT(target_id, worker_id, thread_id) DO UPDATE SET
             scope = excluded.scope,
             reuse_policy = excluded.reuse_policy,
             status = 'assigned',
             current_runner_id = excluded.current_runner_id,
             last_seen_head = COALESCE(excluded.last_seen_head, worker_thread_sessions.last_seen_head),
             updated_at = excluded.updated_at",
        params![
            target_id,
            worker_id,
            thread_id,
            scope,
            reuse_policy,
            runner_id,
            last_seen_head,
            now,
            now
        ],
    )?;
    let session_id: i64 = conn.query_row(
        "SELECT id FROM worker_thread_sessions
         WHERE target_id = ?1 AND worker_id = ?2 AND thread_id = ?3",
        params![target_id, worker_id, thread_id],
        |row| row.get(0),
    )?;
    write_event(
        conn,
        "worker_thread_session_assigned",
        Some(target_id),
        None,
        &json!({"session_id": session_id, "runner_id": runner_id, "thread_id": thread_id}),
    )?;
    Ok(Some(json!({
        "session_id": session_id,
        "status": "assigned",
        "action": "create_new_thread",
        "thread_id": thread_id,
        "worker_id": worker_id,
        "scope": scope,
        "reuse_policy": reuse_policy,
    })))
}

fn backfill_completed_runner_thread(
    conn: &Connection,
    target_id: &str,
    runner_id: i64,
    workorder_id: &str,
    thread_id: &str,
    command: &mut Value,
) -> Result<Value> {
    let already_recorded = command
        .pointer("/handoff/thread_id")
        .and_then(Value::as_str)
        == Some(thread_id);
    let now = now_iso();
    command["handoff"]["status"] = json!("completed_from_result");
    command["handoff"]["thread_id"] = json!(thread_id);
    command["codex_app_thread"]["thread_id"] = json!(thread_id);
    if !already_recorded {
        command["handoff"]["thread_id_backfilled_at"] = json!(now);
    }

    let assigned_session =
        mark_worker_thread_session_assigned(conn, target_id, runner_id, thread_id, command)?;
    if let Some(session) = assigned_session.as_ref() {
        command["worker_thread_session"]["action"] = session["action"].clone();
        command["worker_thread_session"]["session_id"] = session["session_id"].clone();
        command["worker_thread_session"]["thread_id"] = session["thread_id"].clone();
    }

    let latest_result = latest_result_for_workorder(conn, target_id, workorder_id)?;
    let result_id = latest_result.as_ref().and_then(|result| result.get("id"));
    let session_after_result = if let Some(result) = latest_result.as_ref() {
        let session =
            update_session_after_runner_result(conn, target_id, runner_id, workorder_id, result)?;
        sync_command_worker_session_after_result(command, &session, runner_id);
        if command.pointer("/handoff/ingested_result").is_none() {
            command["handoff"]["ingested_result"] = result.clone();
        }
        session
    } else {
        Value::Null
    };

    set_runner_state(conn, target_id, runner_id, "completed_from_result", command)?;
    write_event(
        conn,
        "runner_handoff_thread_backfilled",
        Some(target_id),
        Some(workorder_id),
        &json!({
            "runner_id": runner_id,
            "thread_id": thread_id,
            "already_recorded": already_recorded,
            "result_id": result_id,
            "assigned_session": assigned_session,
            "session_after_result": session_after_result,
        }),
    )?;

    Ok(json!({
        "status": "completed_from_result",
        "target_id": target_id,
        "workorder_id": workorder_id,
        "runner_id": runner_id,
        "thread_id": thread_id,
        "late_mark_started": true,
        "thread_id_backfilled": !already_recorded,
        "runner_status_preserved": true,
        "session": session_after_result,
    }))
}

fn target_worktree_is_dirty(conn: &Connection, target_id: &str) -> bool {
    target_payload(conn, target_id)
        .ok()
        .and_then(|target| value_string(&target, "/worktree_path", "target worktree path").ok())
        .map(PathBuf::from)
        .filter(|path| path.is_dir() && is_git_checkout(path))
        .map(|path| {
            inspect_git_state(&path)
                .get("dirty")
                .and_then(Value::as_bool)
                .unwrap_or(true)
        })
        .unwrap_or(true)
}

fn update_session_after_runner_result(
    conn: &Connection,
    target_id: &str,
    runner_id: i64,
    workorder_id: &str,
    result: &Value,
) -> Result<Value> {
    let result_id = result.get("id").and_then(Value::as_i64);
    let result_status = result
        .get("status")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let next_action = result
        .get("next_action")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let workorder = get_workorder(conn, target_id, workorder_id)?;
    let kind = workorder
        .get("kind")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let next_status = if matches!(
        result_status,
        "blocked" | "approval_required" | "safe_fix_candidate"
    ) || next_action == "needs_user"
    {
        "needs_user"
    } else if workorder_requires_worktree_edit(kind)
        && (result_allows_integration(result_status) || target_worktree_is_dirty(conn, target_id))
    {
        "waiting_integration"
    } else {
        "idle"
    };
    let now = now_iso();
    let updated = if next_status == "idle" {
        conn.execute(
            "UPDATE worker_thread_sessions
             SET status = 'idle',
                 current_runner_id = NULL,
                 last_result_id = COALESCE(?1, last_result_id),
                 updated_at = ?2
             WHERE target_id = ?3 AND current_runner_id = ?4",
            params![result_id, now, target_id, runner_id],
        )?
    } else {
        conn.execute(
            "UPDATE worker_thread_sessions
             SET status = ?1,
                 last_result_id = COALESCE(?2, last_result_id),
                 updated_at = ?3
             WHERE target_id = ?4 AND current_runner_id = ?5",
            params![next_status, result_id, now, target_id, runner_id],
        )?
    };
    Ok(json!({
        "status": next_status,
        "updated": updated,
        "result_id": result_id,
    }))
}

fn sync_command_worker_session_after_result(
    command: &mut Value,
    session: &Value,
    runner_id: i64,
) -> bool {
    let updated = session
        .get("updated")
        .and_then(Value::as_u64)
        .unwrap_or_default();
    if updated == 0 {
        return false;
    }
    let status = session
        .get("status")
        .and_then(Value::as_str)
        .unwrap_or("idle");
    command["worker_thread_session"]["status"] = json!(status);
    command["worker_thread_session"]["current_runner_id"] = if status == "idle" {
        Value::Null
    } else {
        json!(runner_id)
    };
    if let Some(result_id) = session.get("result_id").and_then(Value::as_i64) {
        command["worker_thread_session"]["last_result_id"] = json!(result_id);
    }
    true
}

fn release_session_after_integration(
    conn: &Connection,
    target_id: &str,
    runner_id: i64,
    integration: &Value,
) -> Result<()> {
    let status = integration
        .get("status")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let reason = integration
        .get("reason")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let terminal = matches!(status, "integrated" | "no_changes")
        || (status == "skipped" && reason == "already_integrated");
    if !terminal {
        return Ok(());
    }
    let now = now_iso();
    let head = integration
        .get("to")
        .or_else(|| integration.get("repo_head"))
        .and_then(Value::as_str);
    conn.execute(
        "UPDATE worker_thread_sessions
         SET status = 'idle',
             current_runner_id = NULL,
             last_seen_head = COALESCE(?1, last_seen_head),
             updated_at = ?2
         WHERE target_id = ?3 AND current_runner_id = ?4",
        params![head, now, target_id, runner_id],
    )?;
    Ok(())
}

fn active_runner_count_for_worker(
    conn: &Connection,
    target_id: &str,
    worker_id: &str,
) -> Result<usize> {
    let runners = list_runner_runs(conn, target_id)?;
    Ok(runners
        .get("runner_runs")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter(|runner| {
            matches!(
                runner.get("runner_status").and_then(Value::as_str),
                Some("handoff_pending" | "handoff_ready" | "handoff_started")
            ) && runner.get("worker_id").and_then(Value::as_str) == Some(worker_id)
        })
        .count())
}

fn worker_has_capacity(conn: &Connection, target_id: &str, worker: &Value) -> Result<bool> {
    let worker_id = worker
        .get("id")
        .and_then(Value::as_str)
        .context("worker id is missing")?;
    let max_concurrency = worker
        .get("max_concurrency")
        .and_then(Value::as_i64)
        .unwrap_or(1)
        .max(1) as usize;
    Ok(active_runner_count_for_worker(conn, target_id, worker_id)? < max_concurrency)
}

fn ensure_worker_capacity(conn: &Connection, target_id: &str, worker: &Value) -> Result<()> {
    if worker_has_capacity(conn, target_id, worker)? {
        return Ok(());
    }
    let worker_id = worker
        .get("id")
        .and_then(Value::as_str)
        .unwrap_or("unknown");
    let max_concurrency = worker
        .get("max_concurrency")
        .and_then(Value::as_i64)
        .unwrap_or(1);
    bail!("worker {worker_id} has reached max_concurrency {max_concurrency} for target {target_id}")
}

fn select_worker_for_kind_with_capacity(
    conn: &Connection,
    target_id: &str,
    kind: &str,
) -> Result<Option<Value>> {
    let workers = list_workers(conn, target_id)?;
    let rows = workers
        .get("workers")
        .and_then(Value::as_array)
        .context("workers payload is missing")?;
    for worker in rows {
        let active = worker
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or_default()
            == "active";
        if active
            && worker_allows_kind(worker, kind)
            && worker_is_dispatchable_for_kind(worker, kind)
            && worker_has_capacity(conn, target_id, worker)?
        {
            return Ok(Some(worker.clone()));
        }
    }
    Ok(None)
}

fn language_label(code: &str) -> String {
    match code {
        "en" | "en-us" | "en-gb" => "English".to_owned(),
        "ja" | "ja-jp" => "Japanese".to_owned(),
        value => value.to_owned(),
    }
}

fn value_string_or<'a>(value: &'a Value, key: &str, default: &'a str) -> &'a str {
    value.get(key).and_then(Value::as_str).unwrap_or(default)
}

fn language_policy_block(language_policy: &Value) -> Result<String> {
    let prompt_language = language_label(value_string_or(language_policy, "prompt_language", "en"));
    let final_response_language = language_label(value_string_or(
        language_policy,
        "final_response_language",
        "ja",
    ));
    let result_summary_language = language_label(value_string_or(
        language_policy,
        "result_summary_language",
        "ja",
    ));
    let pretty = serde_json::to_string_pretty(language_policy)?;
    Ok(format!(
        r#"## Language Policy

Use {prompt_language} for compact operational prompts, intermediate status, and analysis-facing notes.
Write final user-facing reports in {final_response_language}.
Write `codex-automation result submit --summary` values in {result_summary_language}.
Do not translate commands, file paths, code, JSON keys, or literal identifiers.

```json
{pretty}
```
"#
    ))
}

fn render_runner_prompt(
    target_id: &str,
    workorder_id: &str,
    target: &Value,
    workorder: &Value,
    worker: &Option<Value>,
    custom_instructions: &PromptCustomInstructions,
    approval_gate: &Value,
) -> Result<String> {
    let repo_path = target
        .get("repo_path")
        .and_then(Value::as_str)
        .context("target.repo_path is missing")?;
    let working_directory = target
        .get("worktree_path")
        .and_then(Value::as_str)
        .context("target.worktree_path is missing")?;
    let workorder_kind = workorder
        .get("kind")
        .and_then(Value::as_str)
        .context("workorder.kind is missing")?;
    let workorder_title = workorder
        .get("title")
        .and_then(Value::as_str)
        .context("workorder.title is missing")?;
    let worker_name = worker
        .as_ref()
        .and_then(|payload| payload.get("name"))
        .and_then(Value::as_str)
        .unwrap_or("Unassigned worker");
    let worker_id = worker
        .as_ref()
        .and_then(|payload| payload.get("id"))
        .and_then(Value::as_str)
        .unwrap_or("unassigned");
    let sandbox = worker
        .as_ref()
        .and_then(|payload| payload.get("sandbox"))
        .and_then(Value::as_str)
        .unwrap_or("unknown");
    let worker_block = serde_json::to_string_pretty(worker)?;
    let workorder_block = serde_json::to_string_pretty(workorder)?;
    let control_plane_instructions = instruction_block(
        "Control Plane (`workers/control-plane.toml`)",
        &custom_instructions.control_plane,
    );
    let target_instructions = instruction_block(
        "Target (`targets/<target-id>.toml`)",
        &custom_instructions.target,
    );
    let worker_instructions = instruction_block(
        "Worker (`workers/<worker-id>.toml`)",
        &custom_instructions.worker,
    );
    let result_command = result_submit_prefix(target_id, workorder_id);
    let repository_state = repository_state_block(target, workorder)?;
    let approval_gate = approval_gate_block(approval_gate);
    let autonomy_policy_block =
        serde_json::to_string_pretty(target.get("autonomy_policy").unwrap_or(&Value::Null))?;
    let security_policy_block =
        serde_json::to_string_pretty(target.get("security_policy").unwrap_or(&Value::Null))?;
    let language_policy_section =
        language_policy_block(target.get("language_policy").unwrap_or(&Value::Null))?;
    let result_summary_language = language_label(value_string_or(
        target.get("language_policy").unwrap_or(&Value::Null),
        "result_summary_language",
        "ja",
    ));
    let result_examples = if workorder_requires_worktree_edit(workorder_kind) {
        format!(
            r#"{result_command} --status fixed --summary "<summary in {result_summary_language}>" --next-action no_action --json
{result_command} --status safe_fix_candidate --summary "<summary in {result_summary_language}>" --next-action needs_user --json
{result_command} --status tests_passed --summary "<summary in {result_summary_language}>" --next-action no_action --json
{result_command} --status blocked --summary "<summary in {result_summary_language}>" --next-action needs_user --json"#
        )
    } else if workorder_is_security_review(workorder_kind) {
        format!(
            r#"{result_command} --status threat_model --summary "<summary in {result_summary_language}; include security_plugin_used=true/false>" --next-action no_action --json
{result_command} --status security_finding --summary "<summary in {result_summary_language}; include evidence and recommended fix workorder>" --next-action create_followup_workorder --json
{result_command} --status threat_model_findings --summary "<summary in {result_summary_language}; include report path and follow-up scope>" --next-action create_followup_workorder --json
{result_command} --status blocked --summary "<summary in {result_summary_language}>" --next-action needs_user --json"#
        )
    } else if sandbox == "read-only" || workorder_kind.contains("discovery") {
        format!(
            r#"{result_command} --status discovery_no_findings --summary "<summary in {result_summary_language}>" --next-action no_action --json
{result_command} --status discovery_findings --summary "<summary in {result_summary_language}>" --next-action create_followup_workorder --json
{result_command} --status needs_more_investigation --summary "<summary in {result_summary_language}>" --next-action create_followup_workorder --json
{result_command} --status blocked --summary "<summary in {result_summary_language}>" --next-action needs_user --json"#
        )
    } else {
        format!(
            r#"{result_command} --status fixed --summary "<summary in {result_summary_language}>" --next-action no_action --json
{result_command} --status safe_fix_candidate --summary "<summary in {result_summary_language}>" --next-action needs_user --json
{result_command} --status tests_passed --summary "<summary in {result_summary_language}>" --next-action no_action --json
{result_command} --status blocked --summary "<summary in {result_summary_language}>" --next-action needs_user --json"#
        )
    };

    Ok(format!(
        r#"# Codex Automation Worker Handoff

You are acting as a Codex automation worker from a Codex App handoff.

## Assignment

- Target: {target_id}
- Canonical repository path: {repo_path}
- Working directory: {working_directory}
- Workorder: {workorder_id}
- Workorder kind: {workorder_kind}
- Workorder title: {workorder_title}
- Worker: {worker_name} ({worker_id})

## Repository State

{repository_state}

## Approval Gate

{approval_gate}

## Autonomy Policy

This explicit target policy is the source of truth. Treat profile names as
presets only; do not infer additional permissions from them.

```json
{autonomy_policy_block}
```

High-risk path matches are context labels for review and commit separation. They
are not a local-edit stop condition when
`can_edit_local_high_risk_paths=true`. Continue with focused local worktree
edits unless the work requires an explicit approval gate such as push, deploy,
publish, provider-state mutation, destructive commands, dependency changes,
secret handling, auth/security-sensitive production behavior, or DB schema
changes. Use `safe_fix_candidate` only for work that crosses those approval
boundaries or cannot be made safely inside the assigned working directory.

## Security Policy

Security-sensitive discovery findings may be escalated to `security-auditor`
before fix workorders are created. Prefer Codex Security plugin skills when
`plugin_preferred=true`; if unavailable and `fallback_local_review=true`,
perform a clearly labeled local security review instead of claiming plugin
coverage.

```json
{security_policy_block}
```

{language_policy_section}
## Operating Boundaries

- Obey the target repository instructions, including AGENTS.md files.
- Open and work inside the Working directory. Do not edit the canonical repository path directly.
- Do not specify model or model_reasoning_effort in Codex calls.
- Do not push, deploy, delete data, or start long-running services unless the workorder payload and Approval Gate explicitly grant that authority.
- Do not exceed the explicit Autonomy Policy booleans above.
- Respect the worker sandbox, approval policy, autonomy profile, and instructions below.
- Record completion through the codex-automation CLI when available. Do not edit SQLite or app-state files by hand.

## Custom Instructions

Apply these custom instructions in order after system/developer instructions and
target repository AGENTS.md files.

{control_plane_instructions}
{target_instructions}
{worker_instructions}

## Required Result Contract

When finished, prefer running one of these forms:

```bash
{result_examples}
```

For `security_finding` and `threat_model_findings`, prefer `--from-file` with
a JSON object when you have structured evidence. Include fields such as
`security_plugin_used`, `severity`, `priority`, `confidence`, `affected_paths`,
`recommended_fix`, and `reviewed_head` in addition to the required
`workorder_id`, `status`, `summary`, and `next_action`. The heartbeat promotes
validated findings to fix workorders from that structured result.

If the CLI submission is unavailable, make your final response exactly one JSON
object with these fields: `workorder_id`, `status`, `summary`, and
`next_action`. The controller can save that object to the package `result.json`
and ingest it with the runner import-results command from `handoff.md`.

## Worker Definition

```json
{worker_block}
```

## Workorder

```json
{workorder_block}
```
"#
    ))
}

fn is_ignored_scan_dir(name: &str) -> bool {
    if name.starts_with('.') && name != ".github" {
        return true;
    }
    matches!(
        name,
        "__pycache__"
            | "build"
            | "coverage"
            | "dist"
            | "logs"
            | "node_modules"
            | "out"
            | "output"
            | "playwright-report"
            | "target"
            | "tmp"
            | "vendor"
    )
}

fn is_sensitive_scan_file(name: &str, relative_path: &str) -> bool {
    let lower_name = name.to_ascii_lowercase();
    let lower_path = relative_path.to_ascii_lowercase();
    lower_name.starts_with('.')
        || lower_name == ".env"
        || lower_name.starts_with(".env.")
        || lower_name.ends_with(".env")
        || lower_name.ends_with(".env.example")
        || lower_name.ends_with(".env.sample")
        || lower_name.ends_with(".pem")
        || lower_name.ends_with(".key")
        || lower_name.ends_with(".p12")
        || lower_name.ends_with(".pfx")
        || lower_name.ends_with(".pyc")
        || lower_name.ends_with(".sqlite")
        || lower_name.ends_with(".sqlite3")
        || lower_name.ends_with(".db")
        || lower_name == "token.json"
        || lower_name == "tokens.json"
        || lower_name == "credentials.json"
        || lower_name == "credentials.db"
        || lower_name == "access_tokens.db"
        || lower_path.contains("/.env.")
        || lower_path.contains("/.runtime/")
        || lower_path.contains("/.backup/")
}

fn language_for_extension(ext: &str) -> Option<&'static str> {
    match ext {
        "rs" => Some("rust"),
        "py" => Some("python"),
        "ts" | "tsx" | "js" | "jsx" | "mjs" | "cjs" => Some("typescript-javascript"),
        "go" => Some("go"),
        "java" | "kt" => Some("jvm"),
        "rb" => Some("ruby"),
        "php" => Some("php"),
        "cs" => Some("dotnet"),
        "swift" => Some("swift"),
        "sql" => Some("sql"),
        "md" | "mdx" => Some("docs"),
        _ => None,
    }
}

fn scan_repo_dir(
    root: &Path,
    dir: &Path,
    depth: usize,
    language_counts: &mut BTreeMap<String, usize>,
    markers: &mut Vec<String>,
    sample_files: &mut Vec<String>,
    max_files: &mut usize,
    has_tests: &mut bool,
) -> Result<()> {
    if depth > 5 || *max_files == 0 {
        return Ok(());
    }
    let mut entries = fs::read_dir(dir)
        .with_context(|| format!("failed to scan {}", display_path(dir)))?
        .collect::<std::result::Result<Vec<_>, _>>()?;
    entries.sort_by_key(|entry| entry.file_name());
    for entry in entries {
        if *max_files == 0 {
            break;
        }
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().into_owned();
        if path.is_dir() {
            if is_ignored_scan_dir(&name) {
                continue;
            }
            scan_repo_dir(
                root,
                &path,
                depth + 1,
                language_counts,
                markers,
                sample_files,
                max_files,
                has_tests,
            )?;
            continue;
        }
        let rel = path.strip_prefix(root).unwrap_or(&path).to_string_lossy();
        let rel_text = rel.into_owned();
        if is_sensitive_scan_file(&name, &rel_text) {
            continue;
        }
        *max_files -= 1;
        let lower_rel = rel_text.to_ascii_lowercase();
        if lower_rel.contains("test") || lower_rel.contains("spec") {
            *has_tests = true;
        }
        if sample_files.len() < 80 {
            sample_files.push(rel_text.clone());
        }
        if matches!(
            name.as_str(),
            "AGENTS.md"
                | "Cargo.toml"
                | "Dockerfile"
                | "Makefile"
                | "README.md"
                | "docker-compose.yml"
                | "package.json"
                | "pnpm-workspace.yaml"
                | "pyproject.toml"
                | "requirements.txt"
        ) || rel_text.starts_with(".github/workflows/")
            || rel_text.contains("/migrations/")
        {
            markers.push(rel_text.clone());
        }
        if let Some(language) = path
            .extension()
            .and_then(|ext| ext.to_str())
            .and_then(language_for_extension)
        {
            *language_counts.entry(language.to_owned()).or_insert(0) += 1;
        }
    }
    Ok(())
}

fn repo_scan(root: &Path) -> Result<Value> {
    let mut language_counts = BTreeMap::new();
    let mut markers = Vec::new();
    let mut sample_files = Vec::new();
    let mut remaining = 5000;
    let mut has_tests = false;
    scan_repo_dir(
        root,
        root,
        0,
        &mut language_counts,
        &mut markers,
        &mut sample_files,
        &mut remaining,
        &mut has_tests,
    )?;
    markers.sort();
    markers.dedup();
    let mut dominant = language_counts
        .iter()
        .max_by_key(|(_, count)| *count)
        .map(|(language, _)| language.clone())
        .unwrap_or_else(|| "unknown".to_owned());
    if language_counts.len() > 1 && dominant != "unknown" {
        dominant = "mixed".to_owned();
    }
    let suggested_workers = if has_tests {
        json!([
            "repo-maintainer",
            "ops-analyst",
            "release-manager",
            "security-auditor"
        ])
    } else {
        json!(["repo-maintainer", "ops-analyst", "security-auditor"])
    };
    Ok(json!({
        "dominant_profile": dominant,
        "language_counts": language_counts,
        "markers": markers,
        "sample_files": sample_files,
        "scan_limit_reached": remaining == 0,
        "has_tests": has_tests,
        "suggested_workers": suggested_workers,
    }))
}

fn run_git(root: &Path, args: &[&str]) -> std::result::Result<String, String> {
    let output = Command::new("git")
        .arg("-C")
        .arg(root)
        .args(args)
        .output()
        .map_err(|error| error.to_string())?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_owned();
        let stdout = String::from_utf8_lossy(&output.stdout).trim().to_owned();
        let message = if stderr.is_empty() { stdout } else { stderr };
        return Err(message);
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_owned())
}

fn git_required(root: &Path, args: &[&str], context: &str) -> Result<String> {
    run_git(root, args).map_err(|error| anyhow::anyhow!("{context}: {error}"))
}

pub fn inspect_git_state(root: &Path) -> Value {
    let head = match run_git(root, &["rev-parse", "HEAD"]) {
        Ok(value) => value,
        Err(error) => {
            return json!({
                "status": "not_available",
                "reason": error,
                "dirty": null,
            })
        }
    };
    let branch = run_git(root, &["branch", "--show-current"]).unwrap_or_default();
    let status_text = run_git(root, &["status", "--porcelain=v1", "--branch"])
        .unwrap_or_else(|error| format!("## status unavailable: {error}"));
    let mut branch_status = String::new();
    let mut staged = 0;
    let mut unstaged = 0;
    let mut untracked = 0;
    let mut changed = 0;
    for line in status_text.lines() {
        if line.starts_with("## ") {
            branch_status = line.to_owned();
            continue;
        }
        if line.starts_with("??") {
            untracked += 1;
            changed += 1;
            continue;
        }
        let bytes = line.as_bytes();
        if bytes.first().copied().unwrap_or(b' ') != b' ' {
            staged += 1;
        }
        if bytes.get(1).copied().unwrap_or(b' ') != b' ' {
            unstaged += 1;
        }
        changed += 1;
    }
    json!({
        "status": "ok",
        "branch": branch,
        "head": head,
        "branch_status": branch_status,
        "dirty": changed > 0,
        "changed_count": changed,
        "staged_count": staged,
        "unstaged_count": unstaged,
        "untracked_count": untracked,
    })
}

fn directory_is_empty(path: &Path) -> Result<bool> {
    Ok(fs::read_dir(path)
        .with_context(|| format!("failed to read {}", display_path(path)))?
        .next()
        .is_none())
}

fn is_git_checkout(path: &Path) -> bool {
    run_git(path, &["rev-parse", "--is-inside-work-tree"])
        .map(|value| value == "true")
        .unwrap_or(false)
}

fn add_detached_worktree(repo_path: &Path, worktree_path: &Path) -> Result<()> {
    let output = Command::new("git")
        .arg("-C")
        .arg(repo_path)
        .args(["worktree", "add", "--detach"])
        .arg(worktree_path)
        .arg("HEAD")
        .output()
        .with_context(|| {
            format!(
                "failed to run git worktree add for {}",
                display_path(worktree_path)
            )
        })?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_owned();
        let stdout = String::from_utf8_lossy(&output.stdout).trim().to_owned();
        let message = if stderr.is_empty() { stdout } else { stderr };
        bail!(
            "failed to create worktree {} from {}: {}",
            display_path(worktree_path),
            display_path(repo_path),
            message
        );
    }
    Ok(())
}

fn workorder_uses_per_runner_worktree(workorder: &Value) -> bool {
    workorder
        .get("kind")
        .and_then(Value::as_str)
        .map(workorder_requires_worktree_edit)
        .unwrap_or(false)
}

fn ensure_runner_worktree(
    conn: &Connection,
    target_id: &str,
    runner_id: i64,
    target: &Value,
    workorder: &Value,
) -> Result<Value> {
    if !workorder_uses_per_runner_worktree(workorder) {
        return ensure_shared_worktree(conn, target_id, target);
    }

    let repo_path = PathBuf::from(value_string(target, "/repo_path", "target repo path")?);
    let repo_head = git_required(
        &repo_path,
        &["rev-parse", "HEAD"],
        "target repository must be a Git checkout with at least one commit",
    )?;
    let repo_branch = run_git(&repo_path, &["branch", "--show-current"]).unwrap_or_default();
    let control_workspace = control_workspace_path(conn, target_id)?;
    let target_segment = path_segment(target_id, "target id")?;
    let worktree_path = control_workspace
        .join("worktrees")
        .join(format!("{target_segment}-runners"))
        .join(runner_id.to_string());
    let shared_worktree_path = value_string(target, "/worktree_path", "target worktree path")?;
    let workorder_id = workorder
        .get("id")
        .and_then(Value::as_str)
        .unwrap_or("unknown");

    if worktree_path.exists() {
        if worktree_path.is_dir() && directory_is_empty(&worktree_path)? {
            fs::remove_dir(&worktree_path).with_context(|| {
                format!("failed to remove empty {}", display_path(&worktree_path))
            })?;
        } else if !is_git_checkout(&worktree_path) {
            bail!(
                "refusing to use non-git runner worktree path: {}",
                display_path(&worktree_path)
            );
        } else {
            let mut git = inspect_git_state(&worktree_path);
            let dirty = git.get("dirty").and_then(Value::as_bool).unwrap_or(true);
            let current_head = git.get("head").and_then(Value::as_str);
            let mut status = "existing";
            if !dirty && current_head != Some(repo_head.as_str()) {
                git_required(
                    &worktree_path,
                    &["checkout", "--detach", &repo_head],
                    "failed to update clean runner worktree to target HEAD",
                )?;
                git = inspect_git_state(&worktree_path);
                status = "updated";
            }
            let payload = json!({
                "status": status,
                "mode": "per_runner",
                "runner_id": runner_id,
                "path": display_path(&worktree_path),
                "shared_worktree_path": shared_worktree_path,
                "canonical_repo_path": display_path(&repo_path),
                "base_head": repo_head,
                "base_branch": repo_branch,
                "git": git,
            });
            write_event(
                conn,
                "runner_worktree_ready",
                Some(target_id),
                Some(workorder_id),
                &payload,
            )?;
            return Ok(payload);
        }
    }

    if let Some(parent) = worktree_path.parent() {
        fs::create_dir_all(parent)
            .with_context(|| format!("failed to create {}", display_path(parent)))?;
    }
    let _ = run_git(&repo_path, &["worktree", "prune"]);
    add_detached_worktree(&repo_path, &worktree_path)?;
    let payload = json!({
        "status": "created",
        "mode": "per_runner",
        "runner_id": runner_id,
        "path": display_path(&worktree_path),
        "shared_worktree_path": shared_worktree_path,
        "canonical_repo_path": display_path(&repo_path),
        "base_head": repo_head,
        "base_branch": repo_branch,
        "git": inspect_git_state(&worktree_path),
    });
    write_event(
        conn,
        "runner_worktree_ready",
        Some(target_id),
        Some(workorder_id),
        &payload,
    )?;
    Ok(payload)
}

fn ensure_shared_worktree(conn: &Connection, target_id: &str, target: &Value) -> Result<Value> {
    let repo_path = PathBuf::from(value_string(target, "/repo_path", "target repo path")?);
    let worktree_path = PathBuf::from(value_string(
        target,
        "/worktree_path",
        "target worktree path",
    )?);
    let repo_head = git_required(
        &repo_path,
        &["rev-parse", "HEAD"],
        "target repository must be a Git checkout with at least one commit",
    )?;
    let repo_branch = run_git(&repo_path, &["branch", "--show-current"]).unwrap_or_default();

    if worktree_path.exists() {
        if worktree_path.is_dir() && directory_is_empty(&worktree_path)? {
            fs::remove_dir(&worktree_path).with_context(|| {
                format!("failed to remove empty {}", display_path(&worktree_path))
            })?;
        } else if !is_git_checkout(&worktree_path) {
            bail!(
                "refusing to use non-git shared worktree path: {}",
                display_path(&worktree_path)
            );
        } else {
            let mut git = inspect_git_state(&worktree_path);
            let dirty = git.get("dirty").and_then(Value::as_bool).unwrap_or(true);
            let current_head = git.get("head").and_then(Value::as_str);
            let mut status = "existing";
            if !dirty && current_head != Some(repo_head.as_str()) {
                git_required(
                    &worktree_path,
                    &["checkout", "--detach", &repo_head],
                    "failed to update clean shared worktree to target HEAD",
                )?;
                git = inspect_git_state(&worktree_path);
                status = "updated";
            }
            let payload = json!({
                "status": status,
                "mode": "shared_per_target",
                "path": display_path(&worktree_path),
                "canonical_repo_path": display_path(&repo_path),
                "base_head": repo_head,
                "base_branch": repo_branch,
                "git": git,
            });
            write_event(
                conn,
                "shared_worktree_ready",
                Some(target_id),
                None,
                &payload,
            )?;
            return Ok(payload);
        }
    }

    if let Some(parent) = worktree_path.parent() {
        fs::create_dir_all(parent)
            .with_context(|| format!("failed to create {}", display_path(parent)))?;
    }
    let _ = run_git(&repo_path, &["worktree", "prune"]);
    add_detached_worktree(&repo_path, &worktree_path)?;
    let payload = json!({
        "status": "created",
        "mode": "shared_per_target",
        "path": display_path(&worktree_path),
        "canonical_repo_path": display_path(&repo_path),
        "base_head": repo_head,
        "base_branch": repo_branch,
        "git": inspect_git_state(&worktree_path),
    });
    write_event(
        conn,
        "shared_worktree_ready",
        Some(target_id),
        None,
        &payload,
    )?;
    Ok(payload)
}

pub fn generate_target_pack(conn: &Connection, target_id: &str) -> Result<Value> {
    let target = target_payload(conn, target_id)?;
    let repo_path = PathBuf::from(value_string(&target, "/repo_path", "target repo path")?);
    let scan = repo_scan(&repo_path)?;
    let git = inspect_git_state(&repo_path);
    let language_policy = target_language_policy(conn, target_id)?;
    let autonomy_policy = autonomy_policy(conn, target_id)?;
    let security_policy = security_policy(conn, target_id).unwrap_or_else(|error| {
        json!({
            "status": "unavailable",
            "reason": error.to_string(),
        })
    });
    let integration_policy = integration_policy(conn, target_id).unwrap_or_else(|error| {
        json!({
            "status": "unavailable",
            "reason": error.to_string(),
        })
    });
    let scope_registry_generation = workspace::ensure_target_scope_registry(conn, target_id)
        .unwrap_or_else(|error| {
            json!({
                "status": "unavailable",
                "reason": error.to_string(),
            })
        });
    let discovery_policy = discovery_policy(conn, target_id).unwrap_or_else(|error| {
        json!({
            "status": "unavailable",
            "reason": error.to_string(),
        })
    });
    let security_surface_model = if security_policy.get("status").and_then(Value::as_str)
        == Some("unavailable")
        || discovery_policy.get("status").and_then(Value::as_str) == Some("unavailable")
    {
        json!({
            "status": "unavailable",
            "reason": "security or discovery policy unavailable",
        })
    } else {
        security_surface_model(&discovery_policy, &security_policy)
    };
    let dirs = ensure_app_dirs()?;
    let target_segment = path_segment(target_id, "target id")?;
    let pack_root = dirs.artifacts.join("targets").join(target_segment);
    fs::create_dir_all(&pack_root)
        .with_context(|| format!("failed to create {}", display_path(&pack_root)))?;
    let pack_path = pack_root.join("target-pack.json");
    let instructions_path = pack_root.join("instructions.md");
    let generated_at = now_iso();
    let pack = json!({
        "version": 1,
        "target_id": target_id,
        "generated_at": generated_at,
        "target": target,
        "git": git,
        "language_policy": language_policy,
        "autonomy_policy": autonomy_policy,
        "security_policy": security_policy,
        "security_surface_model": security_surface_model,
        "integration_policy": integration_policy,
        "scope_registry_generation": scope_registry_generation,
        "discovery_policy": discovery_policy,
        "scan": scan,
    });
    fs::write(&pack_path, serde_json::to_string_pretty(&pack)?)
        .with_context(|| format!("failed to write {}", display_path(&pack_path)))?;
    let instructions = format!(
        "# Target Pack: {target_id}\n\nGenerated at: {generated_at}\n\nUse this pack as repository context for workorder generation. Prefer read-only discovery before edits. Record results through `codex-automation result submit` or runner final JSON.\n"
    );
    fs::write(&instructions_path, instructions)
        .with_context(|| format!("failed to write {}", display_path(&instructions_path)))?;
    write_event(
        conn,
        "target_pack_generated",
        Some(target_id),
        None,
        &json!({
            "pack_path": display_path(&pack_path),
            "instructions_path": display_path(&instructions_path)
        }),
    )?;
    Ok(json!({
        "status": "generated",
        "target_id": target_id,
        "pack_path": display_path(&pack_path),
        "instructions_path": display_path(&instructions_path),
        "pack": pack,
    }))
}

fn value_string(value: &Value, pointer: &str, name: &str) -> Result<String> {
    value
        .pointer(pointer)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .with_context(|| format!("{name} is missing"))
}

fn set_runner_state(
    conn: &Connection,
    target_id: &str,
    runner_id: i64,
    status: &str,
    command: &Value,
) -> Result<()> {
    let updated_at = now_iso();
    conn.execute(
        "UPDATE runner_runs SET status = ?1, command_json = ?2, updated_at = ?3
         WHERE target_id = ?4 AND id = ?5",
        params![
            status,
            serde_json::to_string(command)?,
            updated_at,
            target_id,
            runner_id
        ],
    )?;
    if let Some(command_path) = command
        .pointer("/package/command_path")
        .and_then(Value::as_str)
        .map(PathBuf::from)
    {
        fs::write(&command_path, serde_json::to_string_pretty(command)?)
            .with_context(|| format!("failed to write {}", display_path(&command_path)))?;
    }
    Ok(())
}

fn workorder_status(conn: &Connection, target_id: &str, workorder_id: &str) -> Result<String> {
    conn.query_row(
        "SELECT status FROM workorders WHERE target_id = ?1 AND id = ?2",
        params![target_id, workorder_id],
        |row| row.get(0),
    )
    .optional()?
    .with_context(|| format!("workorder is not registered: {workorder_id}"))
}

pub fn add_worker(conn: &Connection, target_id: &str, payload: Value) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let worker = worker_payload(&payload)?;
    let worker_id = required_string_field(worker, "id")?;
    let name = required_string_field(worker, "name")?;
    let description = required_string_field(worker, "description")?;
    let skills = required_string_array(worker, "skills")?;
    let allowed_workorder_kinds = required_string_array(worker, "allowed_workorder_kinds")?;
    let sandbox = required_string_field(worker, "sandbox")?;
    let approval_policy = required_string_field(worker, "approval_policy")?;
    let autonomy_profile = required_string_field(worker, "autonomy_profile")?;
    let max_concurrency = required_field(worker, "max_concurrency")?
        .as_i64()
        .filter(|value| *value > 0)
        .context("worker.max_concurrency must be a positive integer")?;
    let custom_instructions = optional_string_field(worker, "custom_instructions")?;
    let config = payload.get("config").cloned().unwrap_or_else(|| json!({}));
    if !config.is_object() {
        bail!("worker config must be an object when present");
    }
    let now = now_iso();
    conn.execute(
        "INSERT INTO workers(
            id, target_id, name, description, status, skills_json,
            allowed_workorder_kinds_json, sandbox, approval_policy, autonomy_profile,
            max_concurrency, instructions, config_json, payload_json, created_at, updated_at
         )
         VALUES (?1, ?2, ?3, ?4, 'active', ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15)
         ON CONFLICT(id, target_id) DO UPDATE SET
            name = excluded.name,
            description = excluded.description,
            status = 'active',
            skills_json = excluded.skills_json,
            allowed_workorder_kinds_json = excluded.allowed_workorder_kinds_json,
            sandbox = excluded.sandbox,
            approval_policy = excluded.approval_policy,
            autonomy_profile = excluded.autonomy_profile,
            max_concurrency = excluded.max_concurrency,
            instructions = excluded.instructions,
            config_json = excluded.config_json,
            payload_json = excluded.payload_json,
            updated_at = excluded.updated_at",
        params![
            worker_id,
            target_id,
            name,
            description,
            serde_json::to_string(&skills)?,
            serde_json::to_string(&allowed_workorder_kinds)?,
            sandbox,
            approval_policy,
            autonomy_profile,
            max_concurrency,
            custom_instructions,
            serde_json::to_string(&config)?,
            serde_json::to_string(&payload)?,
            now,
            now,
        ],
    )?;
    write_event(
        conn,
        "worker_registered",
        Some(target_id),
        None,
        &json!({"worker_id": worker_id, "skills": skills, "allowed_workorder_kinds": allowed_workorder_kinds}),
    )?;
    Ok(json!({
        "status": "registered",
        "target_id": target_id,
        "worker_id": worker_id,
        "worker_status": "active",
        "name": name,
        "skills": skills,
        "allowed_workorder_kinds": allowed_workorder_kinds,
        "sandbox": sandbox,
        "approval_policy": approval_policy,
        "autonomy_profile": autonomy_profile,
        "max_concurrency": max_concurrency,
        "custom_instructions": custom_instructions,
    }))
}

pub fn list_workers(conn: &Connection, target_id: &str) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let mut statement = conn.prepare(
        "SELECT id, target_id, name, description, status, skills_json, allowed_workorder_kinds_json,
                sandbox, approval_policy, autonomy_profile, max_concurrency, instructions, config_json,
                created_at, updated_at
         FROM workers WHERE target_id = ?1 ORDER BY id",
    )?;
    let rows = statement.query_map(params![target_id], |row| {
        let skills_text: String = row.get(5)?;
        let allowed_text: String = row.get(6)?;
        let config_text: String = row.get(12)?;
        let skills: Value = serde_json::from_str(&skills_text).unwrap_or_else(|_| json!([]));
        let allowed: Value = serde_json::from_str(&allowed_text).unwrap_or_else(|_| json!([]));
        let config: Value = serde_json::from_str(&config_text).unwrap_or_else(|_| json!({}));
        Ok(json!({
            "id": row.get::<_, String>(0)?,
            "target_id": row.get::<_, String>(1)?,
            "name": row.get::<_, String>(2)?,
            "description": row.get::<_, String>(3)?,
            "status": row.get::<_, String>(4)?,
            "skills": skills,
            "allowed_workorder_kinds": allowed,
            "sandbox": row.get::<_, String>(7)?,
            "approval_policy": row.get::<_, String>(8)?,
            "autonomy_profile": row.get::<_, String>(9)?,
            "max_concurrency": row.get::<_, i64>(10)?,
            "custom_instructions": row.get::<_, String>(11)?,
            "config": config,
            "created_at": row.get::<_, String>(13)?,
            "updated_at": row.get::<_, String>(14)?,
        }))
    })?;
    let mut workers = Vec::new();
    for row in rows {
        workers.push(row?);
    }
    Ok(json!({"status": "ok", "target_id": target_id, "workers": workers}))
}

pub fn get_worker(conn: &Connection, target_id: &str, worker_id: &str) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let row: Option<Value> = conn
        .query_row(
            "SELECT id, target_id, name, description, status, skills_json, allowed_workorder_kinds_json,
                    sandbox, approval_policy, autonomy_profile, max_concurrency, instructions, config_json,
                    created_at, updated_at
             FROM workers WHERE target_id = ?1 AND id = ?2",
            params![target_id, worker_id],
            |row| {
                let skills_text: String = row.get(5)?;
                let allowed_text: String = row.get(6)?;
                let config_text: String = row.get(12)?;
                let skills: Value = serde_json::from_str(&skills_text).unwrap_or_else(|_| json!([]));
                let allowed: Value = serde_json::from_str(&allowed_text).unwrap_or_else(|_| json!([]));
                let config: Value = serde_json::from_str(&config_text).unwrap_or_else(|_| json!({}));
                Ok(json!({
                    "id": row.get::<_, String>(0)?,
                    "target_id": row.get::<_, String>(1)?,
                    "name": row.get::<_, String>(2)?,
                    "description": row.get::<_, String>(3)?,
                    "worker_status": row.get::<_, String>(4)?,
                    "skills": skills,
                    "allowed_workorder_kinds": allowed,
                    "sandbox": row.get::<_, String>(7)?,
                    "approval_policy": row.get::<_, String>(8)?,
                    "autonomy_profile": row.get::<_, String>(9)?,
                    "max_concurrency": row.get::<_, i64>(10)?,
                    "custom_instructions": row.get::<_, String>(11)?,
                    "config": config,
                    "created_at": row.get::<_, String>(13)?,
                    "updated_at": row.get::<_, String>(14)?,
                }))
            },
        )
        .optional()?;
    let Some(mut payload) = row else {
        bail!("worker is not registered: {worker_id}");
    };
    payload
        .as_object_mut()
        .context("worker payload is not an object")?
        .insert("status".to_owned(), json!("ok"));
    Ok(payload)
}

pub fn create_workorder(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
    kind: &str,
    title: &str,
    payload: Value,
) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let workorder_id = required(workorder_id, "workorder id")?;
    let kind = required(kind, "workorder kind")?;
    let title = required(title, "workorder title")?;
    if !payload.is_object() {
        bail!("workorder payload must be a JSON object");
    }
    let now = now_iso();
    conn.execute(
        "INSERT INTO workorders(id, target_id, kind, status, title, payload_json, created_at, updated_at)
         VALUES (?1, ?2, ?3, 'queued', ?4, ?5, ?6, ?7)",
        params![
            workorder_id,
            target_id,
            kind,
            title,
            serde_json::to_string(&payload)?,
            now,
            now,
        ],
    )?;
    write_event(
        conn,
        "workorder_created",
        Some(target_id),
        Some(&workorder_id),
        &json!({"kind": kind, "title": title}),
    )?;
    Ok(json!({
        "status": "created",
        "target_id": target_id,
        "workorder_id": workorder_id,
        "workorder_status": "queued",
        "kind": kind,
        "title": title,
    }))
}

pub fn list_workorders(conn: &Connection, target_id: &str) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let mut statement = conn.prepare(
        "SELECT id, target_id, kind, status, title, payload_json, created_at, updated_at
         FROM workorders WHERE target_id = ?1 ORDER BY created_at, id",
    )?;
    let rows = statement.query_map(params![target_id], |row| {
        let payload_text: String = row.get(5)?;
        let payload: Value = serde_json::from_str(&payload_text).unwrap_or_else(|_| json!({}));
        Ok(json!({
            "id": row.get::<_, String>(0)?,
            "target_id": row.get::<_, String>(1)?,
            "kind": row.get::<_, String>(2)?,
            "status": row.get::<_, String>(3)?,
            "title": row.get::<_, String>(4)?,
            "payload": payload,
            "created_at": row.get::<_, String>(6)?,
            "updated_at": row.get::<_, String>(7)?,
        }))
    })?;
    let mut workorders = Vec::new();
    for row in rows {
        workorders.push(row?);
    }
    Ok(json!({"status": "ok", "target_id": target_id, "workorders": workorders}))
}

pub fn get_workorder(conn: &Connection, target_id: &str, workorder_id: &str) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let row: Option<Value> = conn
        .query_row(
            "SELECT id, target_id, kind, status, title, payload_json, created_at, updated_at
             FROM workorders WHERE target_id = ?1 AND id = ?2",
            params![target_id, workorder_id],
            |row| {
                let payload_text: String = row.get(5)?;
                let payload: Value =
                    serde_json::from_str(&payload_text).unwrap_or_else(|_| json!({}));
                Ok(json!({
                    "id": row.get::<_, String>(0)?,
                    "target_id": row.get::<_, String>(1)?,
                    "kind": row.get::<_, String>(2)?,
                    "workorder_status": row.get::<_, String>(3)?,
                    "title": row.get::<_, String>(4)?,
                    "payload": payload,
                    "created_at": row.get::<_, String>(6)?,
                    "updated_at": row.get::<_, String>(7)?,
                }))
            },
        )
        .optional()?;
    let Some(mut payload) = row else {
        bail!("workorder is not registered: {workorder_id}");
    };
    payload
        .as_object_mut()
        .context("workorder payload is not an object")?
        .insert("status".to_owned(), json!("ok"));
    Ok(payload)
}

fn plan_discovery_workorders(
    conn: &Connection,
    target_id: &str,
    max_new_workorders: usize,
) -> Result<Value> {
    if let Some(active) = active_blocking_workorder(conn, target_id, None, "repo_discovery")? {
        return Ok(json!({
            "status": "active_workorder_exists",
            "target_id": target_id,
            "workorder_id": active.get("workorder_id").and_then(Value::as_str),
            "workorder_status": active.get("workorder_status").and_then(Value::as_str),
            "kind": active.get("kind").and_then(Value::as_str),
            "title": active.get("title").and_then(Value::as_str),
            "candidate_kind": "repo_discovery",
        }));
    }
    let discovery = discovery_policy(conn, target_id)?;
    let open_discoveries = open_repo_discovery_workorders(conn, target_id)?;
    let max_parallel = discovery
        .get("max_parallel_workorders")
        .and_then(Value::as_i64)
        .unwrap_or(1)
        .max(1) as usize;
    if open_discoveries.len() >= max_parallel {
        return Ok(json!({
            "status": "parallel_discovery_limit_reached",
            "target_id": target_id,
            "open_count": open_discoveries.len(),
            "max_parallel_workorders": max_parallel,
            "open_workorders": open_discoveries,
        }));
    }
    let available = max_parallel
        .saturating_sub(open_discoveries.len())
        .min(max_new_workorders.max(1));
    let current_head = current_target_head(conn, target_id)?;
    let scope_states = discovery_scope_states(conn, target_id)?;
    let selection = select_next_discovery_scopes(
        &discovery,
        &open_discoveries,
        &scope_states,
        Some(&current_head),
        available,
    );
    let mut workorders = Vec::new();
    let base_timestamp = Utc::now().timestamp_millis();
    for (index, scope) in selection.scopes.iter().enumerate() {
        let scope_definition = discovery_scope_definition(&discovery, scope);
        let title = scope_definition
            .get("title")
            .and_then(Value::as_str)
            .map(str::to_owned)
            .unwrap_or_else(|| discovery_title(scope));
        workorders.push(json!({
            "status": "planned",
            "target_id": target_id,
            "action": "create_repo_discovery_workorder",
            "workorder_id": format!("repo-maintainer-{base_timestamp}-{}", open_discoveries.len() + index + 1),
            "scope": scope,
            "title": title,
            "scope_definition": scope_definition,
        }));
    }
    Ok(json!({
        "status": if workorders.is_empty() { "no_discovery_scope_available" } else { "planned" },
        "target_id": target_id,
        "action": "create_repo_discovery_workorders",
        "planned_count": workorders.len(),
        "open_count": open_discoveries.len(),
        "max_parallel_workorders": max_parallel,
        "max_new_workorders_per_heartbeat": max_new_workorders,
        "workorders": workorders,
        "selection": {
            "current_head": selection.current_head,
            "selected_scopes": selection.scopes,
            "skipped_scopes": selection.skipped_scopes,
        },
        "discovery": discovery,
    }))
}

pub fn run_loop_once(conn: &Connection, target_id: &str, dry_run: bool) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let queued: Option<(String, String, String)> = conn
        .query_row(
            "SELECT id, kind, title FROM workorders
             WHERE target_id = ?1 AND status = 'queued'
             ORDER BY
               CASE kind
                 WHEN 'maintenance_fix' THEN 0
                 WHEN 'test_repair' THEN 1
                 WHEN 'code_review' THEN 2
                 WHEN 'security_review' THEN 3
                 WHEN 'security_scan' THEN 4
                 WHEN 'threat_model' THEN 5
                 WHEN 'repo_discovery' THEN 6
                 ELSE 7
               END,
               created_at,
               id
             LIMIT 1",
            params![target_id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .optional()?;
    if let Some((workorder_id, kind, title)) = queued {
        if let Some(active) = active_blocking_workorder(conn, target_id, None, &kind)? {
            return Ok(json!({
                "status": "active_workorder_exists",
                "target_id": target_id,
                "workorder_id": active.get("workorder_id").and_then(Value::as_str),
                "workorder_status": active.get("workorder_status").and_then(Value::as_str),
                "kind": active.get("kind").and_then(Value::as_str),
                "title": active.get("title").and_then(Value::as_str),
                "candidate_kind": kind,
            }));
        }
        if dry_run {
            return Ok(json!({
                "status": "planned",
                "target_id": target_id,
                "action": "mark_ready_for_worker",
                "workorder_id": workorder_id,
                "kind": kind,
                "title": title,
            }));
        }
        let now = now_iso();
        conn.execute(
            "UPDATE workorders SET status = 'ready_for_worker', updated_at = ?1
             WHERE target_id = ?2 AND id = ?3",
            params![now, target_id, workorder_id],
        )?;
        conn.execute(
            "INSERT INTO loop_runs(target_id, status, summary, payload_json, created_at)
             VALUES (?1, 'ready_for_worker', ?2, ?3, ?4)",
            params![
                target_id,
                format!("Marked workorder {workorder_id} ready for worker"),
                serde_json::to_string(&json!({"workorder_id": workorder_id, "kind": kind}))?,
                now,
            ],
        )?;
        write_event(
            conn,
            "loop_ready_for_worker",
            Some(target_id),
            Some(&workorder_id),
            &json!({"kind": kind}),
        )?;
        return Ok(json!({
            "status": "ready_for_worker",
            "target_id": target_id,
            "workorder_id": workorder_id,
            "kind": kind,
            "title": title,
        }));
    }
    if let Some(active) = active_blocking_workorder(conn, target_id, None, "repo_discovery")? {
        return Ok(json!({
            "status": "active_workorder_exists",
            "target_id": target_id,
            "workorder_id": active.get("workorder_id").and_then(Value::as_str),
            "workorder_status": active.get("workorder_status").and_then(Value::as_str),
            "kind": active.get("kind").and_then(Value::as_str),
            "title": active.get("title").and_then(Value::as_str),
            "candidate_kind": "repo_discovery",
        }));
    }
    let discovery = discovery_policy(conn, target_id)?;
    let open_discoveries = open_repo_discovery_workorders(conn, target_id)?;
    let max_parallel = discovery
        .get("max_parallel_workorders")
        .and_then(Value::as_i64)
        .unwrap_or(1)
        .max(1) as usize;
    if open_discoveries.len() >= max_parallel {
        return Ok(json!({
            "status": "parallel_discovery_limit_reached",
            "target_id": target_id,
            "open_count": open_discoveries.len(),
            "max_parallel_workorders": max_parallel,
            "open_workorders": open_discoveries,
        }));
    }
    let current_head = current_target_head(conn, target_id)?;
    let scope_states = discovery_scope_states(conn, target_id)?;
    let selection = select_next_discovery_scopes(
        &discovery,
        &open_discoveries,
        &scope_states,
        Some(&current_head),
        1,
    );
    let Some(scope) = selection.scopes.first().cloned() else {
        return Ok(json!({
            "status": "no_discovery_scope_available",
            "target_id": target_id,
            "open_count": open_discoveries.len(),
            "open_workorders": open_discoveries,
            "selection": {
                "current_head": selection.current_head,
                "selected_scopes": selection.scopes,
                "skipped_scopes": selection.skipped_scopes,
            },
            "discovery": discovery,
        }));
    };
    let scope_definition = discovery_scope_definition(&discovery, &scope);
    let title = scope_definition
        .get("title")
        .and_then(Value::as_str)
        .map(str::to_owned)
        .unwrap_or_else(|| discovery_title(&scope));
    let workorder_id = format!(
        "repo-maintainer-{}-{}",
        Utc::now().timestamp_millis(),
        open_discoveries.len() + 1
    );
    if dry_run {
        return Ok(json!({
            "status": "planned",
            "target_id": target_id,
            "action": "create_repo_discovery_workorder",
            "workorder_id": workorder_id,
            "scope": scope,
            "scope_definition": scope_definition,
            "selection": {
                "current_head": selection.current_head,
                "selected_scopes": selection.scopes,
                "skipped_scopes": selection.skipped_scopes,
            },
            "discovery": discovery,
        }));
    }
    let pack = generate_target_pack(conn, target_id)?;
    let target_head = pack.pointer("/pack/git/head").and_then(Value::as_str);
    let scope_registry_path = discovery
        .pointer("/scope_registry/path")
        .and_then(Value::as_str);
    let created = create_workorder(
        conn,
        target_id,
        &workorder_id,
        "repo_discovery",
        &title,
        json!({
            "created_by": "loop_run",
            "mode": "observe",
            "scope": scope,
            "scope_definition": scope_definition,
            "scope_registry_path": scope_registry_path,
            "parallel_group": "repo_discovery",
            "read_only": true,
            "target_head": target_head,
            "target_pack_path": pack.get("pack_path").and_then(Value::as_str),
        }),
    )?;
    conn.execute(
        "INSERT INTO loop_runs(target_id, status, summary, payload_json, created_at)
         VALUES (?1, 'created_workorder', ?2, ?3, ?4)",
        params![
            target_id,
            format!("Created discovery workorder {workorder_id}"),
            serde_json::to_string(&json!({"workorder_id": workorder_id}))?,
            now_iso(),
        ],
    )?;
    Ok(json!({
        "status": "created_workorder",
        "target_id": target_id,
        "scope": scope,
        "workorder": created,
    }))
}

fn integrate_runner(
    conn: &Connection,
    target_id: &str,
    runner: &Value,
    policy: &Value,
    dry_run: bool,
    shared_checkpoint: &mut Option<Value>,
) -> Result<Value> {
    let runner_id = runner
        .get("id")
        .and_then(Value::as_i64)
        .context("runner id is missing")?;
    let runner_status = runner
        .get("runner_status")
        .and_then(Value::as_str)
        .unwrap_or_default();
    if runner_status != "completed_from_result" {
        return Ok(json!({
            "runner_id": runner_id,
            "status": "skipped",
            "reason": "runner_not_completed",
            "runner_status": runner_status,
        }));
    }
    if runner_has_terminal_integration_marker(runner) {
        return Ok(json!({
            "runner_id": runner_id,
            "status": "skipped",
            "reason": "already_integrated",
        }));
    }
    let workorder_id = runner
        .get("workorder_id")
        .and_then(Value::as_str)
        .context("runner workorder_id is missing")?;
    let Some(result) = latest_result_for_workorder(conn, target_id, workorder_id)? else {
        return Ok(json!({
            "runner_id": runner_id,
            "status": "skipped",
            "reason": "no_result",
        }));
    };
    let result_status = result
        .get("status")
        .and_then(Value::as_str)
        .unwrap_or_default();
    if !result_allows_integration(result_status) {
        return Ok(json!({
            "runner_id": runner_id,
            "status": "skipped",
            "reason": "result_status_not_integratable",
            "result": result,
        }));
    }

    let target = target_payload(conn, target_id)?;
    let repo_path = PathBuf::from(value_string(&target, "/repo_path", "target repo path")?);
    let worktree_path = runner_integration_worktree_path(runner, &target)?;
    let worktree_mode = runner
        .pointer("/command/worktree/mode")
        .and_then(Value::as_str)
        .unwrap_or("shared_per_target");
    if !worktree_path.is_dir() || !is_git_checkout(&worktree_path) {
        return Ok(block_integration(
            "worker_worktree_missing",
            json!({"worktree_path": display_path(&worktree_path), "worktree_mode": worktree_mode}),
        ));
    }

    let mode = policy
        .get("mode")
        .and_then(Value::as_str)
        .unwrap_or("fast_forward_only");
    if mode != "fast_forward_only" {
        return Ok(block_integration(
            "unsupported_integration_mode",
            json!({"mode": mode, "supported": ["fast_forward_only"]}),
        ));
    }
    let expected_branch = policy
        .get("canonical_branch")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim();
    let actual_branch = run_git(&repo_path, &["branch", "--show-current"]).unwrap_or_default();
    if expected_branch.is_empty() {
        return Ok(block_integration(
            "canonical_branch_unresolved",
            json!({"actual_branch": actual_branch}),
        ));
    }
    if actual_branch != expected_branch {
        return Ok(block_integration(
            "canonical_branch_mismatch",
            json!({"expected": expected_branch, "actual": actual_branch}),
        ));
    }

    let auto_commit = policy
        .get("auto_commit")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    let changed_paths = git_status_paths(&worktree_path)?;
    let base_repo_head = git_required(
        &repo_path,
        &["rev-parse", "HEAD"],
        "failed to read repo HEAD",
    )?;
    let worktree_head_for_checkpoint = git_required(
        &worktree_path,
        &["rev-parse", "HEAD"],
        "failed to read worker worktree HEAD before checkpoint",
    )?;
    let worker_changed_paths =
        if changed_paths.is_empty() && base_repo_head != worktree_head_for_checkpoint {
            git_diff_paths(
                &worktree_path,
                &base_repo_head,
                &worktree_head_for_checkpoint,
            )?
        } else {
            changed_paths.clone()
        };
    let canonical_checkpoint = shared_canonical_checkpoint(
        &repo_path,
        workorder_id,
        policy,
        dry_run,
        shared_checkpoint,
        &worker_changed_paths,
    )?;
    if canonical_checkpoint.get("status").and_then(Value::as_str) == Some("blocked") {
        return Ok(canonical_checkpoint);
    }

    let high_risk = high_risk_changed_paths(&changed_paths, policy);
    let secret_paths: Vec<String> = changed_paths
        .iter()
        .filter(|path| secret_checkpoint_path(path))
        .cloned()
        .collect();
    if !secret_paths.is_empty() {
        return Ok(block_integration(
            "worker_secret_changed_paths",
            json!({"paths": secret_paths, "all_changed_paths": changed_paths}),
        ));
    }
    let max_file_bytes = policy
        .get("canonical_checkpoint_max_file_bytes")
        .and_then(Value::as_i64)
        .unwrap_or(10_485_760)
        .max(1) as u64;
    let large_paths: Vec<String> = changed_paths
        .iter()
        .filter(|path| large_checkpoint_path(&worktree_path, path, max_file_bytes))
        .cloned()
        .collect();
    if !large_paths.is_empty() {
        return Ok(block_integration(
            "worker_large_changed_paths",
            json!({
                "paths": large_paths,
                "max_file_bytes": max_file_bytes,
                "all_changed_paths": changed_paths,
            }),
        ));
    }
    if !changed_paths.is_empty() {
        if !auto_commit {
            return Ok(block_integration(
                "worktree_dirty_auto_commit_disabled",
                json!({"changed_paths": changed_paths}),
            ));
        }
        if dry_run {
            return Ok(json!({
                "runner_id": runner_id,
                "status": "planned",
                "action": "auto_commit_then_sync_and_fast_forward",
                "canonical_checkpoint": canonical_checkpoint,
                "changed_paths": changed_paths,
                "high_risk_paths": high_risk,
                "worktree_mode": worktree_mode,
                "worktree_path": display_path(&worktree_path),
            }));
        }
        git_required(
            &worktree_path,
            &["add", "--all"],
            "failed to stage worker worktree changes",
        )?;
        let message = format!("codex-automation: integrate {workorder_id}");
        git_required(
            &worktree_path,
            &["commit", "-m", &message],
            "failed to auto-commit worker worktree changes",
        )?;
    }

    let repo_head = git_required(
        &repo_path,
        &["rev-parse", "HEAD"],
        "failed to read repo HEAD",
    )?;
    let worktree_sync = rebase_worktree_onto(&worktree_path, &repo_head, policy, dry_run)?;
    if worktree_sync.get("status").and_then(Value::as_str) == Some("blocked") {
        return Ok(worktree_sync);
    }
    let worktree_head = git_required(
        &worktree_path,
        &["rev-parse", "HEAD"],
        "failed to read worker worktree HEAD",
    )?;
    if repo_head == worktree_head {
        if dry_run && canonical_checkpoint.get("status").and_then(Value::as_str) == Some("planned")
        {
            return Ok(json!({
                "runner_id": runner_id,
                "status": "planned",
                "action": "canonical_checkpoint_only",
                "canonical_checkpoint": canonical_checkpoint,
                "worktree_sync": worktree_sync,
                "repo_head": repo_head,
                "worktree_head": worktree_head,
                "worktree_mode": worktree_mode,
                "worktree_path": display_path(&worktree_path),
            }));
        }
        return Ok(json!({
            "runner_id": runner_id,
            "status": "no_changes",
            "canonical_checkpoint": canonical_checkpoint,
            "worktree_sync": worktree_sync,
            "repo_head": repo_head,
            "worktree_head": worktree_head,
            "worktree_mode": worktree_mode,
            "worktree_path": display_path(&worktree_path),
        }));
    }
    if !command_success(
        &worktree_path,
        &["merge-base", "--is-ancestor", &repo_head, &worktree_head],
    ) {
        return Ok(block_integration(
            "not_fast_forward",
            json!({"repo_head": repo_head, "worktree_head": worktree_head}),
        ));
    }
    let diff_paths = git_diff_paths(&worktree_path, &repo_head, &worktree_head)?;
    let high_risk = high_risk_changed_paths(&diff_paths, policy);
    let secret_paths: Vec<String> = diff_paths
        .iter()
        .filter(|path| secret_checkpoint_path(path))
        .cloned()
        .collect();
    if !secret_paths.is_empty() {
        return Ok(block_integration(
            "worker_secret_committed_paths",
            json!({"paths": secret_paths, "all_changed_paths": diff_paths}),
        ));
    }

    let test_result = run_required_tests(&worktree_path, policy, dry_run)?;
    if test_result.get("status").and_then(Value::as_str) == Some("failed") {
        return Ok(block_integration("required_tests_failed", test_result));
    }
    if dry_run {
        return Ok(json!({
            "runner_id": runner_id,
            "status": "planned",
            "action": "fast_forward",
            "canonical_checkpoint": canonical_checkpoint,
            "worktree_sync": worktree_sync,
            "repo_head": repo_head,
            "worktree_head": worktree_head,
            "changed_paths": diff_paths,
            "high_risk_paths": high_risk,
            "worktree_mode": worktree_mode,
            "worktree_path": display_path(&worktree_path),
            "tests": test_result,
        }));
    }

    git_required(
        &repo_path,
        &["merge", "--ff-only", &worktree_head],
        "failed to fast-forward canonical repository",
    )?;
    let post_integrate_worktree_sync = if policy_bool(policy, "post_integrate_worktree_sync", true)
    {
        rebase_worktree_onto(&worktree_path, &worktree_head, policy, false)?
    } else {
        json!({"status": "skipped", "reason": "post_integrate_worktree_sync_disabled"})
    };
    let integration = json!({
        "status": "integrated",
        "mode": "fast_forward_only",
        "runner_id": runner_id,
        "workorder_id": workorder_id,
        "result": result,
        "canonical_checkpoint": canonical_checkpoint,
        "worktree_sync": worktree_sync,
        "post_integrate_worktree_sync": post_integrate_worktree_sync,
        "worktree_mode": worktree_mode,
        "worktree_path": display_path(&worktree_path),
        "from": repo_head,
        "to": worktree_head,
        "branch": actual_branch,
        "changed_paths": diff_paths,
        "high_risk_paths": high_risk,
        "tests": test_result,
        "push_policy": policy.get("push_policy").cloned().unwrap_or_else(|| json!("never")),
        "integrated_at": now_iso(),
    });
    write_event(
        conn,
        "worktree_integrated",
        Some(target_id),
        Some(workorder_id),
        &integration,
    )?;
    Ok(integration)
}

fn runner_integration_worktree_path(runner: &Value, target: &Value) -> Result<PathBuf> {
    if let Some(path) = runner
        .pointer("/command/worktree/path")
        .or_else(|| runner.pointer("/command/working_directory"))
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
    {
        return Ok(PathBuf::from(path));
    }
    Ok(PathBuf::from(value_string(
        target,
        "/worktree_path",
        "target worktree path",
    )?))
}

fn runner_has_terminal_integration_marker(runner: &Value) -> bool {
    let Some(integration) = runner.pointer("/command/integration") else {
        return false;
    };
    match integration.get("status").and_then(Value::as_str) {
        Some("integrated" | "no_changes") => return true,
        Some("skipped")
            if integration.get("reason").and_then(Value::as_str) == Some("already_integrated") =>
        {
            return true;
        }
        _ => {}
    }
    integration
        .get("integrated_at")
        .and_then(Value::as_str)
        .map(str::trim)
        .is_some_and(|value| !value.is_empty())
}

fn should_store_integration_result(runner: &Value, integration: &Value) -> bool {
    if runner_has_terminal_integration_marker(runner)
        && integration.get("reason").and_then(Value::as_str) == Some("already_integrated")
    {
        return false;
    }
    true
}

pub fn integrate_target(conn: &mut Connection, target_id: &str, dry_run: bool) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let policy = integration_policy(conn, target_id)?;
    if !policy
        .get("auto_merge")
        .and_then(Value::as_bool)
        .unwrap_or(false)
    {
        return Ok(json!({
            "status": "disabled",
            "target_id": target_id,
            "reason": "auto_merge_disabled",
            "policy": policy,
        }));
    }
    let local_confirmation_policy = json!({
        "requires_user_confirmation": policy
            .get("requires_user_confirmation")
            .and_then(Value::as_bool)
            .unwrap_or(false),
        "dirty_requires_user_confirmation": policy
            .get("dirty_requires_user_confirmation")
            .and_then(Value::as_bool)
            .unwrap_or(false),
        "local_commit_policy": "autonomous",
        "external_side_effect_policy": "push_deploy_publish_remain_gated",
    });
    let runners = list_runner_runs(conn, target_id)?;
    let mut integrations = Vec::new();
    let mut shared_checkpoint = None;
    for runner in runners
        .get("runner_runs")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default()
    {
        let integration = integrate_runner(
            conn,
            target_id,
            &runner,
            &policy,
            dry_run,
            &mut shared_checkpoint,
        )?;
        let runner_id = runner
            .get("id")
            .and_then(Value::as_i64)
            .context("runner id is missing")?;
        let mut command = runner
            .get("command")
            .cloned()
            .context("runner command is missing")?;
        command["integration"] = integration.clone();
        if !dry_run {
            release_session_after_integration(conn, target_id, runner_id, &integration)?;
        }
        if !dry_run && should_store_integration_result(&runner, &integration) {
            let runner_status = runner
                .get("runner_status")
                .and_then(Value::as_str)
                .unwrap_or("completed_from_result");
            set_runner_state(conn, target_id, runner_id, runner_status, &command)?;
        }
        integrations.push(integration);
    }
    let integrated_count = integrations
        .iter()
        .filter(|item| item.get("status").and_then(Value::as_str) == Some("integrated"))
        .count();
    let blocked_count = integrations
        .iter()
        .filter(|item| item.get("status").and_then(Value::as_str) == Some("blocked"))
        .count();
    Ok(json!({
        "status": "ok",
        "target_id": target_id,
        "dry_run": dry_run,
        "policy": policy,
        "local_confirmation_policy": local_confirmation_policy,
        "integrated_count": integrated_count,
        "blocked_count": blocked_count,
        "integrations": integrations,
    }))
}

pub fn run_heartbeat(
    conn: &mut Connection,
    target_id: &str,
    dry_run: bool,
    max_dispatches: Option<usize>,
) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let autonomy = autonomy_policy(conn, target_id)?;
    let discovery = discovery_policy(conn, target_id)?;
    let target_dispatch_cap = autonomy
        .get("max_dispatches_per_heartbeat")
        .and_then(Value::as_i64)
        .unwrap_or(1)
        .max(1) as usize;
    let effective_max_dispatches = max_dispatches
        .unwrap_or(target_dispatch_cap)
        .min(target_dispatch_cap);
    let max_loop_actions = discovery
        .get("max_new_workorders_per_heartbeat")
        .and_then(Value::as_i64)
        .unwrap_or(1)
        .max(1) as usize;
    let stale_ready_workorders = recover_stale_ready_workorders(conn, target_id, dry_run)?;
    let stale_handoffs = recover_stale_handoff_ready_runners(conn, target_id, dry_run)?;
    let followups = create_pending_followup_workorders(conn, target_id, dry_run)?;
    let followups_for_output = followups.clone();
    let integration = integrate_target(conn, target_id, dry_run)?;
    let threat_model = create_pending_threat_model_workorder(conn, target_id, dry_run)?;
    let threat_model_for_output = threat_model.clone();
    let pack = if dry_run {
        json!({"status": "planned", "target_id": target_id, "action": "generate_target_pack"})
    } else {
        generate_target_pack(conn, target_id)?
    };
    let mut actions = Vec::new();
    let has_planned_followups = dry_run
        && followups
            .get("planned_count")
            .and_then(Value::as_u64)
            .unwrap_or(0)
            > 0;
    if has_planned_followups {
        actions.push(json!({"phase": "followup", "result": followups}));
    } else {
        if matches!(
            threat_model.get("status").and_then(Value::as_str),
            Some("created" | "planned")
        ) {
            actions.push(json!({"phase": "security", "result": threat_model}));
        }
        let mut created_workorders = 0usize;
        let mut loop_iterations = 0usize;
        let max_loop_iterations = max_loop_actions
            .saturating_mul(2)
            .saturating_add(effective_max_dispatches)
            .saturating_add(4);
        while created_workorders < max_loop_actions && loop_iterations < max_loop_iterations {
            loop_iterations += 1;
            let first_loop = run_loop_once(conn, target_id, dry_run)?;
            let first_status = first_loop
                .get("status")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_owned();
            if dry_run {
                let result = if first_status == "planned"
                    && first_loop.get("action").and_then(Value::as_str)
                        == Some("create_repo_discovery_workorder")
                {
                    plan_discovery_workorders(conn, target_id, max_loop_actions)?
                } else {
                    first_loop
                };
                actions.push(json!({"phase": "loop", "result": result}));
                break;
            }
            actions.push(json!({"phase": "loop", "result": first_loop}));
            if first_status == "created_workorder" {
                created_workorders += 1;
                let second_loop = run_loop_once(conn, target_id, false)?;
                let second_status = second_loop
                    .get("status")
                    .and_then(Value::as_str)
                    .unwrap_or_default()
                    .to_owned();
                actions.push(json!({"phase": "loop", "result": second_loop}));
                if second_status != "ready_for_worker" {
                    break;
                }
                continue;
            }
            if first_status == "ready_for_worker" {
                continue;
            }
            break;
        }
    }
    let mut dispatched = Vec::new();
    for _ in 0..effective_max_dispatches {
        let Some(workorder) = first_ready_workorder(conn, target_id)? else {
            break;
        };
        let workorder_id = workorder
            .get("id")
            .and_then(Value::as_str)
            .context("ready workorder id is missing")?;
        let kind = workorder
            .get("kind")
            .and_then(Value::as_str)
            .context("ready workorder kind is missing")?;
        let Some(worker) = select_worker_for_kind_with_capacity(conn, target_id, kind)? else {
            dispatched.push(json!({
                "status": "skipped",
                "reason": "worker_concurrency_full",
                "workorder_id": workorder_id,
                "kind": kind,
            }));
            break;
        };
        let worker_id = worker
            .get("id")
            .and_then(Value::as_str)
            .context("selected worker id is missing")?;
        if dry_run {
            let source_head = workorder
                .get("payload")
                .and_then(|payload| source_head_from_workorder_payload(payload));
            let current_head = current_target_head(conn, target_id).ok();
            if matches!(
                (source_head.as_deref(), current_head.as_deref()),
                (Some(source), Some(current)) if source != current
            ) {
                dispatched.push(json!({
                    "status": "skipped",
                    "reason": "stale_ready_workorder",
                    "workorder_id": workorder_id,
                    "kind": kind,
                    "worker_id": worker_id,
                    "source_head": source_head,
                    "current_head": current_head,
                }));
                break;
            }
            dispatched.push(json!({
                "status": "planned",
                "workorder_id": workorder_id,
                "kind": kind,
                "worker_id": worker_id,
                "handoff": "planned",
            }));
            break;
        }
        let package = dispatch_runner_plan(conn, target_id, workorder_id, Some(worker_id))?;
        dispatched.push(package);
    }
    let successful_dispatch_count = dispatched
        .iter()
        .filter(|item| {
            matches!(
                item.get("status").and_then(Value::as_str),
                Some("handoff_ready" | "planned")
            )
        })
        .count();
    let handoff_queue_limit = effective_max_dispatches
        .saturating_add(successful_dispatch_count)
        .max(1);
    let handoff_queue_runners =
        handoff_pending_runners(conn, target_id, Some(handoff_queue_limit))?;
    let handoff_queue = json!({
        "status": if handoff_queue_runners.is_empty() { "empty" } else { "pending" },
        "target_id": target_id,
        "pending_count": handoff_queue_runners.len(),
        "limit": handoff_queue_limit,
        "runners": handoff_queue_runners,
    });
    let last_loop_result = actions
        .last()
        .and_then(|action| action.get("result"))
        .cloned()
        .unwrap_or(Value::Null);
    let dispatch_summary = if successful_dispatch_count == 0 {
        let loop_status = last_loop_result
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or("unknown");
        let pending_handoff =
            match handoff_pending_for_workorder(conn, target_id, &last_loop_result)? {
                Some(pending) => Some(pending),
                None => first_handoff_pending_runner(conn, target_id)?,
            };
        let reason = if dispatched.iter().any(|item| {
            item.get("reason").and_then(Value::as_str) == Some("worker_concurrency_full")
        }) {
            "worker_concurrency_full"
        } else if pending_handoff.is_some() {
            "worker_thread_launch_pending"
        } else {
            match loop_status {
                "active_workorder_exists" => "active_workorder_exists",
                "planned" => "dry_run_no_ready_workorders",
                _ => "no_ready_workorders",
            }
        };
        let mut summary = json!({
            "status": if pending_handoff.is_some() { "handoff_pending" } else { "idle" },
            "reason": reason,
            "dispatched_count": 0,
            "loop_status": loop_status,
            "active_workorder": last_loop_result,
        });
        if let Some(pending_handoff) = pending_handoff {
            summary["handoff"] = pending_handoff;
        }
        summary
    } else {
        json!({
            "status": "dispatched",
            "dispatched_count": successful_dispatch_count,
            "handoff_pending_count": handoff_queue
                .get("pending_count")
                .and_then(Value::as_u64)
                .unwrap_or(0),
        })
    };
    Ok(json!({
        "status": "ok",
        "target_id": target_id,
        "dry_run": dry_run,
        "execution": "codex_app_handoff",
        "runner_execution": "package_only",
        "result_completion": {
            "status": "inline",
            "primary_command": "codex-automation result submit",
            "fallback_command": "codex-automation runner import-results",
        },
        "stale_ready_workorders": stale_ready_workorders,
        "stale_handoffs": stale_handoffs,
        "followups": followups_for_output,
        "integration": integration,
        "threat_model": threat_model_for_output,
        "target_pack": pack,
        "actions": actions,
        "handoff_queue": handoff_queue,
        "dispatch_summary": dispatch_summary,
        "dispatched": dispatched,
    }))
}

pub fn dispatch_runner_plan(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
    worker_id: Option<&str>,
) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    ensure_workorder_exists(conn, target_id, workorder_id)?;
    let status = workorder_status(conn, target_id, workorder_id)?;
    if status == "handoff_ready" {
        bail!("workorder already has a runner handoff: {workorder_id}");
    }
    if status != "queued" && status != "ready_for_worker" && status != "needs_user" {
        bail!("workorder {workorder_id} is not dispatchable from status {status}");
    }
    let workorder = get_workorder(conn, target_id, workorder_id)?;
    let workorder_kind = workorder
        .get("kind")
        .and_then(Value::as_str)
        .context("workorder kind is missing")?;
    if let Some(active) =
        active_blocking_workorder(conn, target_id, Some(workorder_id), workorder_kind)?
    {
        bail!(
            "target {target_id} already has active workorder {} ({})",
            active
                .get("workorder_id")
                .and_then(Value::as_str)
                .unwrap_or("unknown"),
            active
                .get("workorder_status")
                .and_then(Value::as_str)
                .unwrap_or("unknown")
        );
    }
    let worker = worker_id
        .map(|id| ensure_worker_matches_workorder(conn, target_id, workorder_id, id))
        .transpose()?;
    if let Some(worker) = worker.as_ref() {
        ensure_worker_capacity(conn, target_id, worker)?;
    }
    let approval_gate = approval_gate_for_dispatch(conn, target_id, &workorder, &worker)?;
    let mut target = target_payload(conn, target_id)?;
    let autonomy = autonomy_policy(conn, target_id)?;
    ensure_autonomy_allows_dispatch(target_id, &workorder, &autonomy)?;
    let language = target_language_policy(conn, target_id)?;
    let security = security_policy(conn, target_id)?;
    let shared_worktree_path = target
        .get("worktree_path")
        .and_then(Value::as_str)
        .map(str::to_owned);
    target
        .as_object_mut()
        .context("target payload is not an object")?
        .insert("autonomy_policy".to_owned(), autonomy);
    target
        .as_object_mut()
        .context("target payload is not an object")?
        .insert("language_policy".to_owned(), language);
    target
        .as_object_mut()
        .context("target payload is not an object")?
        .insert("security_policy".to_owned(), security);
    let now = now_iso();
    let placeholder = json!({
        "runner": "codex-app",
        "mode": "handoff_pending",
        "target_id": target_id,
        "workorder_id": workorder_id,
        "worker": worker.clone(),
    });
    conn.execute(
        "INSERT INTO runner_runs(target_id, workorder_id, status, command_json, created_at, updated_at)
         VALUES (?1, ?2, 'handoff_pending', ?3, ?4, ?5)",
        params![
            target_id,
            workorder_id,
            serde_json::to_string(&placeholder)?,
            now,
            now
        ],
    )?;
    let runner_id = conn.last_insert_rowid();
    let worktree = ensure_runner_worktree(conn, target_id, runner_id, &target, &workorder)?;
    let working_directory = worktree
        .get("path")
        .and_then(Value::as_str)
        .unwrap_or("unknown")
        .to_owned();
    if let Some(shared_worktree_path) = shared_worktree_path {
        target
            .as_object_mut()
            .context("target payload is not an object")?
            .insert(
                "shared_worktree_path".to_owned(),
                json!(shared_worktree_path),
            );
    }
    target
        .as_object_mut()
        .context("target payload is not an object")?
        .insert("worktree_path".to_owned(), json!(working_directory.clone()));
    let control_workspace = control_workspace_path(conn, target_id)?;
    let custom_instructions = prompt_custom_instructions(conn, target_id, &worker)?;
    let dirs = ensure_app_dirs()?;
    let target_segment = path_segment(target_id, "target id")?;
    let package_dir = dirs
        .artifacts
        .join("runners")
        .join(target_segment)
        .join(runner_id.to_string());
    fs::create_dir_all(&package_dir)
        .with_context(|| format!("failed to create {}", display_path(&package_dir)))?;
    let prompt_path = package_dir.join("prompt.md");
    let handoff_path = package_dir.join("handoff.md");
    let command_path = package_dir.join("command.json");
    let result_path = package_dir.join("result.json");
    let binary_path = automation_binary_path();
    let result_command = result_submit_prefix(target_id, workorder_id);
    let import_command = format!("{binary_path} runner import-results {target_id} --json");
    let prompt = render_runner_prompt(
        target_id,
        workorder_id,
        &target,
        &workorder,
        &worker,
        &custom_instructions,
        &approval_gate,
    )?;
    fs::write(&prompt_path, prompt)
        .with_context(|| format!("failed to write {}", display_path(&prompt_path)))?;
    let worker_thread_session =
        plan_worker_thread_handoff(conn, target_id, runner_id, &workorder, &worker)?;
    let thread_action = worker_thread_session
        .get("action")
        .and_then(Value::as_str)
        .unwrap_or("create_new_thread");
    let thread_instructions = if thread_action == "reuse_existing_thread" {
        format!(
            "Send handoff.launch_message to the existing Codex App worker thread {} in the control_workspace project. Do not paste prompt.md contents into the thread; the launch message points the worker at prompt_path and working_directory. codex-automation does not launch Codex processes.",
            worker_thread_session
                .get("thread_id")
                .and_then(Value::as_str)
                .unwrap_or("<missing-thread-id>")
        )
    } else {
        "Create a Codex App worker thread in the control_workspace project and send handoff.launch_message to that thread. Do not paste prompt.md contents into the thread; the launch message points the worker at prompt_path and working_directory. codex-automation does not launch Codex processes.".to_owned()
    };
    let thread_id = worker_thread_session
        .get("thread_id")
        .and_then(Value::as_str)
        .map(str::to_owned);
    let launch_message = format!(
        "Please run this codex-automation worker handoff.\n\nPrompt file:\n{prompt_path}\n\nWorking directory:\n{working_directory}\n\nOpen the working directory, read the prompt file, follow it, and submit the result with the command described there. Do not ask the controller to paste the prompt contents.",
        prompt_path = display_path(&prompt_path),
    );
    let handoff = format!(
        r#"# Codex Automation Handoff

This package is for the control-plane thread. Worker thread action:

`{}`

Give the selected Codex App worker thread this short launch message, not the
full prompt file contents:

```text
{}
```

The worker will read the full prompt from:

`{}`

Control workspace project:

`{}`

Working directory:

`{}`

When the worker finishes, record the result with:

```bash
{result_command} --status <status> --summary "..." --next-action <action> --json
```

If the worker returns a final JSON object instead, save that object to:

`{}`

Then import that file explicitly:

```bash
{import_command}
```
"#,
        thread_action,
        launch_message,
        display_path(&prompt_path),
        display_path(&control_workspace),
        working_directory,
        display_path(&result_path),
    );
    fs::write(&handoff_path, handoff)
        .with_context(|| format!("failed to write {}", display_path(&handoff_path)))?;
    let command = json!({
        "runner": "codex-app",
        "mode": "handoff",
        "execution": "package_only",
        "binary_path": binary_path,
        "target_id": target_id,
        "workorder_id": workorder_id,
        "worker": worker,
        "target": target,
        "workorder": workorder,
        "working_directory": working_directory,
        "worktree": worktree,
        "control_workspace": display_path(&control_workspace),
        "approval_gate": approval_gate,
        "handoff": {
            "status": "ready",
            "medium": "codex_app",
            "instructions": thread_instructions,
            "launch_message": launch_message,
            "result_path": display_path(&result_path)
        },
        "worker_thread_session": worker_thread_session,
        "codex_app_thread": {
            "type": "project",
            "projectId": display_path(&control_workspace),
            "environment": {
                "type": "local"
            },
            "thread_id": thread_id,
            "worker_working_directory": working_directory
        },
        "package": {
            "root": display_path(&package_dir),
            "prompt_path": display_path(&prompt_path),
            "handoff_path": display_path(&handoff_path),
            "command_path": display_path(&command_path),
            "result_path": display_path(&result_path)
        },
        "result_contract": {
            "command": result_command,
            "fallback_import_command": import_command,
            "target_id": target_id,
            "workorder_id": workorder_id,
            "final_json_fields": ["workorder_id", "status", "summary", "next_action"]
        }
    });
    fs::write(&command_path, serde_json::to_string_pretty(&command)?)
        .with_context(|| format!("failed to write {}", display_path(&command_path)))?;
    let updated_at = now_iso();
    conn.execute(
        "UPDATE runner_runs SET status = 'handoff_ready', command_json = ?1, updated_at = ?2
         WHERE target_id = ?3 AND id = ?4",
        params![
            serde_json::to_string(&command)?,
            updated_at,
            target_id,
            runner_id
        ],
    )?;
    conn.execute(
        "UPDATE workorders SET status = 'handoff_ready', updated_at = ?1
         WHERE target_id = ?2 AND id = ?3",
        params![updated_at, target_id, workorder_id],
    )?;
    write_event(
        conn,
        "runner_handoff_ready",
        Some(target_id),
        Some(workorder_id),
        &json!({
            "runner_id": runner_id,
            "prompt_path": display_path(&prompt_path),
            "handoff_path": display_path(&handoff_path),
            "result_path": display_path(&result_path),
            "command_path": display_path(&command_path)
        }),
    )?;
    Ok(json!({
        "status": "handoff_ready",
        "target_id": target_id,
        "workorder_id": workorder_id,
        "runner_id": runner_id,
        "command": command,
    }))
}

pub fn render_prompt_for_workorder(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
    worker_id: Option<&str>,
) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    ensure_workorder_exists(conn, target_id, workorder_id)?;
    let worker = worker_id
        .map(|id| ensure_worker_matches_workorder(conn, target_id, workorder_id, id))
        .transpose()?;
    let mut target = target_payload(conn, target_id)?;
    let autonomy = autonomy_policy(conn, target_id)?;
    let language = target_language_policy(conn, target_id)?;
    let security = security_policy(conn, target_id)?;
    target
        .as_object_mut()
        .context("target payload is not an object")?
        .insert("autonomy_policy".to_owned(), autonomy);
    target
        .as_object_mut()
        .context("target payload is not an object")?
        .insert("language_policy".to_owned(), language);
    target
        .as_object_mut()
        .context("target payload is not an object")?
        .insert("security_policy".to_owned(), security);
    let workorder = get_workorder(conn, target_id, workorder_id)?;
    let custom_instructions = prompt_custom_instructions(conn, target_id, &worker)?;
    let approval_gate = approval_gate_preview(conn, target_id, &workorder, &worker);
    let prompt = render_runner_prompt(
        target_id,
        workorder_id,
        &target,
        &workorder,
        &worker,
        &custom_instructions,
        &approval_gate,
    )?;
    Ok(json!({
        "status": "rendered",
        "target_id": target_id,
        "workorder_id": workorder_id,
        "worker_id": worker.as_ref().and_then(|value| value.get("id")).and_then(Value::as_str),
        "custom_instructions": {
            "control_plane": custom_instructions.control_plane,
            "target": custom_instructions.target,
            "worker": custom_instructions.worker,
        },
        "approval_gate": approval_gate,
        "prompt": prompt,
    }))
}

fn refresh_one_runner(conn: &mut Connection, runner: &Value) -> Result<Value> {
    let target_id = runner
        .get("target_id")
        .and_then(Value::as_str)
        .context("runner target_id is missing")?;
    let runner_id = runner
        .get("id")
        .and_then(Value::as_i64)
        .context("runner id is missing")?;
    let workorder_id = runner
        .get("workorder_id")
        .and_then(Value::as_str)
        .context("runner workorder_id is missing")?;
    let runner_status = runner
        .get("runner_status")
        .and_then(Value::as_str)
        .context("runner_status is missing")?;
    let mut command = runner
        .get("command")
        .cloned()
        .context("runner command is missing")?;
    if let Some(result) = latest_result_for_workorder(conn, target_id, workorder_id)? {
        sync_workorder_status_from_latest_result(conn, target_id, workorder_id)?;
        let session =
            update_session_after_runner_result(conn, target_id, runner_id, workorder_id, &result)?;
        let session_synced =
            sync_command_worker_session_after_result(&mut command, &session, runner_id);
        if runner_status != "completed_from_result" || session_synced {
            command["handoff"]["status"] = json!("completed_from_result");
            command["handoff"]["completed_at"] = json!(now_iso());
            command["handoff"]["ingested_result"] = result;
            set_runner_state(
                conn,
                target_id,
                runner_id,
                "completed_from_result",
                &command,
            )?;
        }
        return Ok(json!({"runner_id": runner_id, "status": "completed_from_result"}));
    }
    if let Some(result_path) = command
        .pointer("/package/result_path")
        .and_then(Value::as_str)
        .map(PathBuf::from)
    {
        if result_path.is_file() {
            let text = fs::read_to_string(&result_path)
                .with_context(|| format!("failed to read {}", display_path(&result_path)))?;
            if let Ok(result_payload) = serde_json::from_str::<Value>(&text) {
                if result_payload.get("workorder_id").and_then(Value::as_str) == Some(workorder_id)
                {
                    submit_result(conn, target_id, result_payload)?;
                    return Ok(json!({"runner_id": runner_id, "status": "completed_from_result"}));
                }
            }
        }
    }
    Ok(json!({"runner_id": runner_id, "status": runner_status}))
}

fn sync_workorder_status_from_latest_result(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
) -> Result<()> {
    let Some(result) = latest_result_for_workorder(conn, target_id, workorder_id)? else {
        return Ok(());
    };
    let result_status = result
        .get("status")
        .and_then(Value::as_str)
        .context("result status is missing")?;
    let workorder_status = workorder_status_for_result(result_status);
    conn.execute(
        "UPDATE workorders SET status = ?1, updated_at = ?2
         WHERE target_id = ?3 AND id = ?4 AND status <> ?1",
        params![workorder_status, now_iso(), target_id, workorder_id],
    )?;
    Ok(())
}

pub fn import_runner_results(conn: &mut Connection, target_id: &str) -> Result<Value> {
    let listed = list_runner_runs(conn, target_id)?;
    let runners = listed
        .get("runner_runs")
        .and_then(Value::as_array)
        .context("runner_runs is missing")?
        .clone();
    let mut refreshed = Vec::new();
    for runner in runners {
        refreshed.push(refresh_one_runner(conn, &runner)?);
    }
    Ok(json!({
        "status": "ok",
        "target_id": target_id,
        "runner_import": {
            "checked": refreshed.len(),
            "runners": refreshed
        }
    }))
}

pub fn list_runner_runs(conn: &Connection, target_id: &str) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let mut statement = conn.prepare(
        "SELECT id, target_id, workorder_id, status, command_json, created_at, updated_at
         FROM runner_runs WHERE target_id = ?1 ORDER BY id",
    )?;
    let rows = statement.query_map(params![target_id], |row| {
        let command_text: String = row.get(4)?;
        let command: Value = serde_json::from_str(&command_text).unwrap_or_else(|_| json!({}));
        let worker_id = command
            .pointer("/worker/id")
            .and_then(Value::as_str)
            .map(str::to_owned);
        let worker_name = command
            .pointer("/worker/name")
            .and_then(Value::as_str)
            .map(str::to_owned);
        Ok(json!({
            "id": row.get::<_, i64>(0)?,
            "target_id": row.get::<_, String>(1)?,
            "workorder_id": row.get::<_, String>(2)?,
            "worker_id": worker_id,
            "worker_name": worker_name,
            "runner_status": row.get::<_, String>(3)?,
            "command": command,
            "created_at": row.get::<_, String>(5)?,
            "updated_at": row.get::<_, String>(6)?,
        }))
    })?;
    let mut runner_runs = Vec::new();
    for row in rows {
        runner_runs.push(row?);
    }
    Ok(json!({"status": "ok", "target_id": target_id, "runner_runs": runner_runs}))
}

pub fn mark_runner_handoff_started(
    conn: &Connection,
    target_id: &str,
    runner_id: i64,
    thread_id: &str,
) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let thread_id = required(thread_id, "thread id")?;
    let runner = get_runner_run(conn, target_id, runner_id)?;
    let runner_status = runner
        .get("runner_status")
        .and_then(Value::as_str)
        .context("runner_status is missing")?;
    let workorder_id = runner
        .get("workorder_id")
        .and_then(Value::as_str)
        .context("runner workorder_id is missing")?;
    let mut command = runner
        .get("command")
        .cloned()
        .context("runner command is missing")?;
    if let Some(existing) = command
        .pointer("/handoff/thread_id")
        .and_then(Value::as_str)
        .filter(|value| !value.trim().is_empty())
    {
        if existing != thread_id {
            bail!(
                "runner {runner_id} is already marked started with a different thread id: {existing}"
            );
        }
    }
    if let Some(planned) = command
        .pointer("/codex_app_thread/thread_id")
        .and_then(Value::as_str)
        .filter(|value| !value.trim().is_empty())
    {
        if planned != thread_id {
            bail!("runner {runner_id} is planned for worker thread {planned}, not {thread_id}");
        }
    }
    if runner_status == "completed_from_result" {
        return backfill_completed_runner_thread(
            conn,
            target_id,
            runner_id,
            workorder_id,
            &thread_id,
            &mut command,
        );
    }
    if runner_status != "handoff_ready" && runner_status != "handoff_started" {
        bail!("runner {runner_id} is not handoff-ready: {runner_status}");
    }
    let now = now_iso();
    command["handoff"]["status"] = json!("started");
    command["handoff"]["thread_id"] = json!(thread_id);
    command["handoff"]["started_at"] = json!(now);
    command["codex_app_thread"]["thread_id"] = json!(thread_id);
    if let Some(session) =
        mark_worker_thread_session_assigned(conn, target_id, runner_id, &thread_id, &command)?
    {
        command["worker_thread_session"]["status"] = json!("assigned");
        command["worker_thread_session"]["action"] = session["action"].clone();
        command["worker_thread_session"]["session_id"] = session["session_id"].clone();
        command["worker_thread_session"]["thread_id"] = session["thread_id"].clone();
    }
    set_runner_state(conn, target_id, runner_id, "handoff_started", &command)?;
    let current_workorder_status = workorder_status(conn, target_id, workorder_id)?;
    if matches!(
        current_workorder_status.as_str(),
        "queued" | "ready_for_worker" | "handoff_ready" | "handoff_started"
    ) {
        conn.execute(
            "UPDATE workorders SET status = 'handoff_started', updated_at = ?1
             WHERE target_id = ?2 AND id = ?3",
            params![now, target_id, workorder_id],
        )?;
    }
    write_event(
        conn,
        "runner_handoff_started",
        Some(target_id),
        Some(workorder_id),
        &json!({"runner_id": runner_id, "thread_id": thread_id}),
    )?;
    Ok(json!({
        "status": "handoff_started",
        "target_id": target_id,
        "workorder_id": workorder_id,
        "runner_id": runner_id,
        "thread_id": thread_id,
    }))
}

pub fn get_runner_run(conn: &Connection, target_id: &str, runner_id: i64) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let row: Option<Value> = conn
        .query_row(
            "SELECT id, target_id, workorder_id, status, command_json, created_at, updated_at
             FROM runner_runs WHERE target_id = ?1 AND id = ?2",
            params![target_id, runner_id],
            |row| {
                let command_text: String = row.get(4)?;
                let command: Value =
                    serde_json::from_str(&command_text).unwrap_or_else(|_| json!({}));
                let worker_id = command
                    .pointer("/worker/id")
                    .and_then(Value::as_str)
                    .map(str::to_owned);
                let worker_name = command
                    .pointer("/worker/name")
                    .and_then(Value::as_str)
                    .map(str::to_owned);
                Ok(json!({
                    "id": row.get::<_, i64>(0)?,
                    "target_id": row.get::<_, String>(1)?,
                    "workorder_id": row.get::<_, String>(2)?,
                    "worker_id": worker_id,
                    "worker_name": worker_name,
                    "runner_status": row.get::<_, String>(3)?,
                    "command": command,
                    "created_at": row.get::<_, String>(5)?,
                    "updated_at": row.get::<_, String>(6)?,
                }))
            },
        )
        .optional()?;
    row.with_context(|| format!("runner is not registered: {runner_id}"))
}

pub fn request_approval(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
    approval_id: Option<&str>,
    reason: &str,
) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    ensure_workorder_exists(conn, target_id, workorder_id)?;
    let reason = required(reason, "approval reason")?;
    let approval_id = approval_id
        .map(|value| required(value, "approval id"))
        .transpose()?
        .unwrap_or_else(|| format!("approval-{workorder_id}"));
    let now = now_iso();
    conn.execute(
        "INSERT INTO approvals(id, target_id, workorder_id, status, reason, created_at, updated_at)
         VALUES (?1, ?2, ?3, 'pending', ?4, ?5, ?6)",
        params![approval_id, target_id, workorder_id, reason, now, now],
    )?;
    conn.execute(
        "UPDATE workorders SET status = 'needs_user', updated_at = ?1
         WHERE target_id = ?2 AND id = ?3",
        params![now, target_id, workorder_id],
    )?;
    write_event(
        conn,
        "approval_requested",
        Some(target_id),
        Some(workorder_id),
        &json!({"approval_id": approval_id, "reason": reason}),
    )?;
    Ok(json!({
        "status": "pending",
        "target_id": target_id,
        "workorder_id": workorder_id,
        "approval_id": approval_id,
        "reason": reason,
    }))
}

pub fn list_approvals(conn: &Connection, target_id: &str) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let mut statement = conn.prepare(
        "SELECT id, target_id, workorder_id, status, reason, decision, decided_by, message, created_at, updated_at
         FROM approvals WHERE target_id = ?1 ORDER BY created_at, id",
    )?;
    let rows = statement.query_map(params![target_id], |row| {
        Ok(json!({
            "id": row.get::<_, String>(0)?,
            "target_id": row.get::<_, String>(1)?,
            "workorder_id": row.get::<_, String>(2)?,
            "status": row.get::<_, String>(3)?,
            "reason": row.get::<_, String>(4)?,
            "decision": row.get::<_, Option<String>>(5)?,
            "decided_by": row.get::<_, Option<String>>(6)?,
            "message": row.get::<_, Option<String>>(7)?,
            "created_at": row.get::<_, String>(8)?,
            "updated_at": row.get::<_, String>(9)?,
        }))
    })?;
    let mut approvals = Vec::new();
    for row in rows {
        approvals.push(row?);
    }
    Ok(json!({"status": "ok", "target_id": target_id, "approvals": approvals}))
}

pub fn record_approval(
    conn: &Connection,
    target_id: &str,
    approval_id: &str,
    decision: &str,
    decided_by: &str,
    message: &str,
) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let decision = required(decision, "approval decision")?;
    if decision != "approved" && decision != "rejected" {
        bail!("approval decision must be approved or rejected");
    }
    let decided_by = required(decided_by, "decided_by")?;
    let message = required(message, "approval message")?;
    let existing: Option<String> = conn
        .query_row(
            "SELECT id FROM approvals WHERE target_id = ?1 AND id = ?2",
            params![target_id, approval_id],
            |row| row.get(0),
        )
        .optional()?;
    if existing.is_none() {
        bail!("approval is not registered: {approval_id}");
    }
    let now = now_iso();
    conn.execute(
        "UPDATE approvals
         SET status = 'decided', decision = ?1, decided_by = ?2, message = ?3, updated_at = ?4
         WHERE target_id = ?5 AND id = ?6",
        params![decision, decided_by, message, now, target_id, approval_id],
    )?;
    write_event(
        conn,
        "approval_decided",
        Some(target_id),
        None,
        &json!({"approval_id": approval_id, "decision": decision, "decided_by": decided_by}),
    )?;
    Ok(json!({
        "status": "recorded",
        "target_id": target_id,
        "approval_id": approval_id,
        "decision": decision,
        "decided_by": decided_by,
    }))
}
