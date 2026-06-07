use crate::app_dirs::{display_path, ensure_app_dirs};
use crate::storage::{ensure_target_exists, now_iso, submit_result, write_event};
use anyhow::{bail, Context, Result};
use chrono::Utc;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::collections::BTreeMap;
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
    let worktree = PathBuf::from(&worktree_path);
    let mut lines = vec![
        format!("Canonical repository: {repo_path}"),
        format!("Shared working directory: {worktree_path}"),
    ];
    if worktree.exists() {
        lines.push("Shared worktree Git state:".to_owned());
        lines.push("```json".to_owned());
        lines.push(
            serde_json::to_string_pretty(&inspect_git_state(&worktree))
                .unwrap_or_else(|_| "{}".to_owned()),
        );
        lines.push("```".to_owned());
    } else {
        lines.push(
            "Shared worktree: not materialized yet; runner dispatch should create it before handoff."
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
    Ok(worker)
}

fn string_has_high_risk_term(value: &str) -> bool {
    let lower = value.to_ascii_lowercase();
    [
        "deploy",
        "prod",
        "production",
        "publish",
        "push",
        "release",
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

fn workorder_requires_approval(workorder: &Value) -> bool {
    let kind = workorder
        .get("kind")
        .and_then(Value::as_str)
        .unwrap_or_default();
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
    let needs_user = workorder_status == "needs_user";
    if !high_risk && !needs_user {
        return Ok(json!({
            "required": false,
            "status": "not_required",
            "reason": "workorder kind and payload do not require explicit approval",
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
    }))
}

fn approval_gate_preview(workorder: &Value, worker: &Option<Value>) -> Value {
    let high_risk = workorder_requires_approval(workorder);
    let workorder_status = workorder
        .get("workorder_status")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let needs_user = workorder_status == "needs_user";
    json!({
        "required": high_risk || needs_user,
        "status": if high_risk || needs_user { "approval_required_for_dispatch" } else { "not_required" },
        "reason": if high_risk { "high_risk_workorder" } else if needs_user { "workorder_needs_user" } else { "workorder kind and payload do not require explicit approval" },
        "approval_policy": approval_policy(worker),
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
        "canonical_dirty_policy": toml_string(section, "canonical_dirty_policy", "block"),
        "worker_base": toml_string(section, "worker_base", "canonical_head"),
        "push_policy": toml_string(section, "push_policy", "never"),
        "requires_user_confirmation": toml_bool(section, "requires_user_confirmation", true),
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

fn git_status_paths(root: &Path) -> Result<Vec<String>> {
    let output = git_required(
        root,
        &["status", "--porcelain=v1"],
        "failed to inspect changed paths",
    )?;
    let mut paths = Vec::new();
    for line in output.lines() {
        if line.len() < 4 {
            continue;
        }
        let path = line[3..].trim();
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
            patterns
                .iter()
                .any(|pattern| path_matches_risk_pattern(path, pattern))
        })
        .cloned()
        .collect()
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

fn active_workorder(
    conn: &Connection,
    target_id: &str,
    exclude_workorder_id: Option<&str>,
) -> Result<Option<Value>> {
    let mut statement = conn.prepare(
        "SELECT id, kind, title, status FROM workorders
         WHERE target_id = ?1
           AND status IN ('ready_for_worker', 'handoff_ready', 'needs_user')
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
         ORDER BY created_at, id LIMIT 1",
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

fn select_worker_for_kind(conn: &Connection, target_id: &str, kind: &str) -> Result<Value> {
    let workers = list_workers(conn, target_id)?;
    let rows = workers
        .get("workers")
        .and_then(Value::as_array)
        .context("workers payload is missing")?;
    rows.iter()
        .find(|worker| {
            worker
                .get("status")
                .and_then(Value::as_str)
                .unwrap_or_default()
                == "active"
                && worker_allows_kind(worker, kind)
        })
        .cloned()
        .with_context(|| format!("no active worker allows workorder kind {kind}"))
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
    let result_examples = if sandbox == "read-only" || workorder_kind.contains("discovery") {
        format!(
            r#"{result_command} --status discovery_no_findings --summary "..." --next-action no_action --json
{result_command} --status discovery_findings --summary "..." --next-action create_followup_workorder --json
{result_command} --status needs_more_investigation --summary "..." --next-action create_followup_workorder --json
{result_command} --status blocked --summary "..." --next-action needs_user --json"#
        )
    } else {
        format!(
            r#"{result_command} --status fixed --summary "..." --next-action no_action --json
{result_command} --status safe_fix_candidate --summary "..." --next-action needs_user --json
{result_command} --status tests_passed --summary "..." --next-action no_action --json
{result_command} --status blocked --summary "..." --next-action needs_user --json"#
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

## Operating Boundaries

- Obey the target repository instructions, including AGENTS.md files.
- Open and work inside the Working directory. Do not edit the canonical repository path directly.
- Do not specify model or model_reasoning_effort in Codex calls.
- Do not push, deploy, delete data, or start long-running services unless the workorder payload and Approval Gate explicitly grant that authority.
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

If the CLI submission is unavailable, make your final response exactly one JSON
object with these fields: `workorder_id`, `status`, `summary`, and
`next_action`. The controller can save that object to the package `result.json`
and ingest it with the runner refresh command from `handoff.md`.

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
        json!(["repo-maintainer", "ops-analyst", "release-manager"])
    } else {
        json!(["repo-maintainer", "ops-analyst"])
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
            "failed to create shared worktree {} from {}: {}",
            display_path(worktree_path),
            display_path(repo_path),
            message
        );
    }
    Ok(())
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
    let integration_policy = integration_policy(conn, target_id).unwrap_or_else(|error| {
        json!({
            "status": "unavailable",
            "reason": error.to_string(),
        })
    });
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
        "integration_policy": integration_policy,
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

fn result_count_for_workorder(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
) -> Result<i64> {
    conn.query_row(
        "SELECT COUNT(*) FROM results WHERE target_id = ?1 AND workorder_id = ?2",
        params![target_id, workorder_id],
        |row| row.get(0),
    )
    .context("failed to count workorder results")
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

pub fn run_loop_once(conn: &Connection, target_id: &str, dry_run: bool) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    if let Some(active) = active_workorder(conn, target_id, None)? {
        return Ok(json!({
            "status": "active_workorder_exists",
            "target_id": target_id,
            "workorder_id": active.get("workorder_id").and_then(Value::as_str),
            "workorder_status": active.get("workorder_status").and_then(Value::as_str),
            "kind": active.get("kind").and_then(Value::as_str),
            "title": active.get("title").and_then(Value::as_str),
        }));
    }
    let queued: Option<(String, String, String)> = conn
        .query_row(
            "SELECT id, kind, title FROM workorders
             WHERE target_id = ?1 AND status = 'queued'
             ORDER BY created_at, id LIMIT 1",
            params![target_id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .optional()?;
    if let Some((workorder_id, kind, title)) = queued {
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
    let workorder_id = format!("repo-maintainer-{}", Utc::now().timestamp_millis());
    if dry_run {
        return Ok(json!({
            "status": "planned",
            "target_id": target_id,
            "action": "create_repo_discovery_workorder",
            "workorder_id": workorder_id,
        }));
    }
    let pack = generate_target_pack(conn, target_id)?;
    let created = create_workorder(
        conn,
        target_id,
        &workorder_id,
        "repo_discovery",
        "Inspect target repository",
        json!({
            "created_by": "loop_run",
            "mode": "observe",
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
        "workorder": created,
    }))
}

fn integrate_runner(
    conn: &Connection,
    target_id: &str,
    runner: &Value,
    policy: &Value,
    dry_run: bool,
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
    if runner
        .pointer("/command/integration/status")
        .and_then(Value::as_str)
        == Some("integrated")
    {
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
    let worktree_path = PathBuf::from(value_string(
        &target,
        "/worktree_path",
        "target worktree path",
    )?);
    if !worktree_path.is_dir() || !is_git_checkout(&worktree_path) {
        return Ok(block_integration(
            "shared_worktree_missing",
            json!({"worktree_path": display_path(&worktree_path)}),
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

    let repo_git = inspect_git_state(&repo_path);
    let repo_dirty = repo_git
        .get("dirty")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    let dirty_policy = policy
        .get("canonical_dirty_policy")
        .and_then(Value::as_str)
        .unwrap_or("block");
    if dirty_policy == "block" && repo_dirty {
        return Ok(block_integration("canonical_repo_dirty", repo_git));
    }

    let auto_commit = policy
        .get("auto_commit")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    let changed_paths = git_status_paths(&worktree_path)?;
    let high_risk = high_risk_changed_paths(&changed_paths, policy);
    if !high_risk.is_empty() {
        return Ok(block_integration(
            "high_risk_changed_paths",
            json!({"paths": high_risk, "all_changed_paths": changed_paths}),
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
                "action": "auto_commit_then_fast_forward",
                "changed_paths": changed_paths,
            }));
        }
        git_required(
            &worktree_path,
            &["add", "--all"],
            "failed to stage shared worktree changes",
        )?;
        let message = format!("codex-automation: integrate {workorder_id}");
        git_required(
            &worktree_path,
            &["commit", "-m", &message],
            "failed to auto-commit shared worktree changes",
        )?;
    }

    let repo_head = git_required(
        &repo_path,
        &["rev-parse", "HEAD"],
        "failed to read repo HEAD",
    )?;
    let worktree_head = git_required(
        &worktree_path,
        &["rev-parse", "HEAD"],
        "failed to read shared worktree HEAD",
    )?;
    if repo_head == worktree_head {
        return Ok(json!({
            "runner_id": runner_id,
            "status": "no_changes",
            "repo_head": repo_head,
            "worktree_head": worktree_head,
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
    if !high_risk.is_empty() {
        return Ok(block_integration(
            "high_risk_committed_paths",
            json!({"paths": high_risk, "all_changed_paths": diff_paths}),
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
            "repo_head": repo_head,
            "worktree_head": worktree_head,
            "changed_paths": diff_paths,
            "tests": test_result,
        }));
    }

    git_required(
        &repo_path,
        &["merge", "--ff-only", &worktree_head],
        "failed to fast-forward canonical repository",
    )?;
    let integration = json!({
        "status": "integrated",
        "mode": "fast_forward_only",
        "runner_id": runner_id,
        "workorder_id": workorder_id,
        "result": result,
        "from": repo_head,
        "to": worktree_head,
        "branch": actual_branch,
        "changed_paths": diff_paths,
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
    if policy
        .get("requires_user_confirmation")
        .and_then(Value::as_bool)
        .unwrap_or(true)
    {
        return Ok(json!({
            "status": "blocked",
            "target_id": target_id,
            "reason": "policy_requires_user_confirmation",
            "policy": policy,
        }));
    }
    let runners = list_runner_runs(conn, target_id)?;
    let mut integrations = Vec::new();
    for runner in runners
        .get("runner_runs")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default()
    {
        let integration = integrate_runner(conn, target_id, &runner, &policy, dry_run)?;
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
        "integrated_count": integrated_count,
        "blocked_count": blocked_count,
        "integrations": integrations,
    }))
}

pub fn run_heartbeat(
    conn: &mut Connection,
    target_id: &str,
    dry_run: bool,
    max_dispatches: usize,
) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let refresh = if dry_run {
        json!({"status": "planned", "target_id": target_id, "action": "refresh_runner_runs"})
    } else {
        refresh_runner_runs(conn, target_id)?
    };
    let integration = integrate_target(conn, target_id, dry_run)?;
    let pack = if dry_run {
        json!({"status": "planned", "target_id": target_id, "action": "generate_target_pack"})
    } else {
        generate_target_pack(conn, target_id)?
    };
    let mut actions = Vec::new();
    let first_loop = run_loop_once(conn, target_id, dry_run)?;
    actions.push(json!({"phase": "loop", "result": first_loop}));
    if !dry_run
        && actions
            .last()
            .and_then(|action| action.pointer("/result/status"))
            .and_then(Value::as_str)
            == Some("created_workorder")
    {
        let second_loop = run_loop_once(conn, target_id, false)?;
        actions.push(json!({"phase": "loop", "result": second_loop}));
    }
    let mut dispatched = Vec::new();
    for _ in 0..max_dispatches.min(1) {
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
        let worker = select_worker_for_kind(conn, target_id, kind)?;
        let worker_id = worker
            .get("id")
            .and_then(Value::as_str)
            .context("selected worker id is missing")?;
        if dry_run {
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
        break;
    }
    let last_loop_result = actions
        .last()
        .and_then(|action| action.get("result"))
        .cloned()
        .unwrap_or(Value::Null);
    let dispatch_summary = if dispatched.is_empty() {
        let loop_status = last_loop_result
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or("unknown");
        let reason = match loop_status {
            "active_workorder_exists" => "active_workorder_exists",
            "planned" => "dry_run_no_ready_workorders",
            _ => "no_ready_workorders",
        };
        json!({
            "status": "idle",
            "reason": reason,
            "dispatched_count": 0,
            "loop_status": loop_status,
            "active_workorder": last_loop_result,
        })
    } else {
        json!({
            "status": "dispatched",
            "dispatched_count": dispatched.len(),
        })
    };
    Ok(json!({
        "status": "ok",
        "target_id": target_id,
        "dry_run": dry_run,
        "execution": "codex_app_handoff",
        "runner_execution": "package_only",
        "refresh": refresh,
        "integration": integration,
        "target_pack": pack,
        "actions": actions,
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
    if let Some(active) = active_workorder(conn, target_id, Some(workorder_id))? {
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
    let workorder = get_workorder(conn, target_id, workorder_id)?;
    let approval_gate = approval_gate_for_dispatch(conn, target_id, &workorder, &worker)?;
    let target = target_payload(conn, target_id)?;
    let worktree = ensure_shared_worktree(conn, target_id, &target)?;
    let control_workspace = control_workspace_path(conn, target_id)?;
    let working_directory = worktree
        .get("path")
        .and_then(Value::as_str)
        .unwrap_or("unknown")
        .to_owned();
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
    let refresh_command = format!("{binary_path} runner refresh {target_id} --json");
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
    let handoff = format!(
        r#"# Codex Automation Handoff

This package is for the control-plane thread. Create a Codex App worker thread
in the control workspace project, then give that worker the contents of:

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

Then run:

```bash
{refresh_command}
```
"#,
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
            "instructions": "Create a Codex App worker thread in the control_workspace project and send prompt_path to that thread. The worker prompt tells the worker to open working_directory before reading or editing target source. codex-automation does not launch Codex processes.",
            "result_path": display_path(&result_path)
        },
        "codex_app_thread": {
            "type": "project",
            "projectId": display_path(&control_workspace),
            "environment": {
                "type": "local"
            },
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
            "refresh_command": refresh_command,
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
    let target = target_payload(conn, target_id)?;
    let workorder = get_workorder(conn, target_id, workorder_id)?;
    let custom_instructions = prompt_custom_instructions(conn, target_id, &worker)?;
    let approval_gate = approval_gate_preview(&workorder, &worker);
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
    if result_count_for_workorder(conn, target_id, workorder_id)? > 0 {
        if runner_status != "completed_from_result" {
            command["handoff"]["status"] = json!("completed_from_result");
            command["handoff"]["completed_at"] = json!(now_iso());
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
                    let recorded = submit_result(conn, target_id, result_payload)?;
                    command["handoff"]["status"] = json!("completed_from_result");
                    command["handoff"]["completed_at"] = json!(now_iso());
                    command["handoff"]["ingested_result"] = recorded;
                    set_runner_state(
                        conn,
                        target_id,
                        runner_id,
                        "completed_from_result",
                        &command,
                    )?;
                    return Ok(json!({"runner_id": runner_id, "status": "completed_from_result"}));
                }
            }
        }
    }
    Ok(json!({"runner_id": runner_id, "status": runner_status}))
}

pub fn refresh_runner_runs(conn: &mut Connection, target_id: &str) -> Result<Value> {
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
        "runner_refresh": {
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
