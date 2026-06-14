use crate::app_dirs::{display_path, ensure_app_dirs};
use anyhow::{bail, Context, Result};
use chrono::Utc;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::fs;
use std::path::PathBuf;
use std::process::Command;

pub const SCHEMA_VERSION: i64 = 5;

const RESULT_STATUSES: &[&str] = &[
    "approval_required",
    "blocked",
    "deploy_blocked",
    "deployed",
    "discovery_findings",
    "discovery_no_findings",
    "failed",
    "fixed",
    "needs_more_investigation",
    "production_deploy_blocked",
    "production_deployed",
    "push_blocked",
    "push_completed",
    "release_published",
    "safe_fix_candidate",
    "security_finding",
    "staging_deploy_blocked",
    "staging_deployed",
    "stale_or_invalid",
    "threat_model",
    "threat_model_findings",
    "tests_failed",
    "tests_passed",
];

pub fn now_iso() -> String {
    Utc::now().to_rfc3339()
}

pub fn connect() -> Result<Connection> {
    let dirs = ensure_app_dirs()?;
    if let Some(parent) = dirs.database.parent() {
        std::fs::create_dir_all(parent).with_context(|| {
            format!("failed to create database parent {}", display_path(parent))
        })?;
    }
    let conn = Connection::open(&dirs.database)
        .with_context(|| format!("failed to open database {}", display_path(&dirs.database)))?;
    conn.pragma_update(None, "foreign_keys", "ON")?;
    conn.pragma_update(None, "journal_mode", "WAL")?;
    initialize_database(&conn)?;
    Ok(conn)
}

pub fn initialize_database(conn: &Connection) -> Result<()> {
    conn.execute_batch(
        "
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS workspaces (
            id TEXT PRIMARY KEY,
            path TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS targets (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            repo_path TEXT NOT NULL,
            worktree_path TEXT NOT NULL,
            profile TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(workspace_id) REFERENCES workspaces(id)
        );

        CREATE TABLE IF NOT EXISTS workorders (
            id TEXT NOT NULL,
            target_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            title TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(id, target_id),
            FOREIGN KEY(target_id) REFERENCES targets(id)
        );

        CREATE TABLE IF NOT EXISTS workers (
            id TEXT NOT NULL,
            target_id TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            status TEXT NOT NULL,
            skills_json TEXT NOT NULL,
            allowed_workorder_kinds_json TEXT NOT NULL,
            sandbox TEXT NOT NULL,
            approval_policy TEXT NOT NULL,
            autonomy_profile TEXT NOT NULL,
            max_concurrency INTEGER NOT NULL,
            instructions TEXT NOT NULL,
            config_json TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(id, target_id),
            FOREIGN KEY(target_id) REFERENCES targets(id)
        );

        CREATE TABLE IF NOT EXISTS results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_id TEXT NOT NULL,
            workorder_id TEXT NOT NULL,
            status TEXT NOT NULL,
            summary TEXT NOT NULL,
            next_action TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(target_id) REFERENCES targets(id)
        );

        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            target_id TEXT,
            workorder_id TEXT,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS approvals (
            id TEXT PRIMARY KEY,
            target_id TEXT NOT NULL,
            workorder_id TEXT NOT NULL,
            status TEXT NOT NULL,
            reason TEXT NOT NULL,
            decision TEXT,
            decided_by TEXT,
            message TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(target_id) REFERENCES targets(id)
        );

        CREATE TABLE IF NOT EXISTS loop_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_id TEXT NOT NULL,
            status TEXT NOT NULL,
            summary TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(target_id) REFERENCES targets(id)
        );

        CREATE TABLE IF NOT EXISTS runner_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_id TEXT NOT NULL,
            workorder_id TEXT NOT NULL,
            status TEXT NOT NULL,
            command_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(target_id) REFERENCES targets(id)
        );

        CREATE TABLE IF NOT EXISTS worker_thread_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_id TEXT NOT NULL,
            worker_id TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            scope TEXT NOT NULL,
            reuse_policy TEXT NOT NULL,
            status TEXT NOT NULL,
            current_runner_id INTEGER,
            last_result_id INTEGER,
            last_seen_head TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(target_id, worker_id, thread_id),
            FOREIGN KEY(target_id) REFERENCES targets(id)
        );

        CREATE TABLE IF NOT EXISTS scope_states (
            target_id TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            status TEXT NOT NULL,
            last_scan_head TEXT,
            last_scan_at TEXT,
            last_result_id INTEGER,
            last_workorder_id TEXT,
            no_findings_streak INTEGER NOT NULL DEFAULT 0,
            finding_count INTEGER NOT NULL DEFAULT 0,
            total_runs INTEGER NOT NULL DEFAULT 0,
            last_summary TEXT,
            suggested_action TEXT,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(target_id, scope_id),
            FOREIGN KEY(target_id) REFERENCES targets(id)
        );
        ",
    )?;
    conn.execute(
        "INSERT INTO metadata(key, value) VALUES('schema_version', ?1)
         ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        params![SCHEMA_VERSION.to_string()],
    )?;
    Ok(())
}

pub fn db_doctor() -> Result<Value> {
    let dirs = ensure_app_dirs()?;
    let conn = connect()?;
    let schema_version: Option<String> = conn
        .query_row(
            "SELECT value FROM metadata WHERE key = 'schema_version'",
            [],
            |row| row.get(0),
        )
        .optional()?;
    let target_count: i64 = conn.query_row("SELECT COUNT(*) FROM targets", [], |row| row.get(0))?;
    let result_count: i64 = conn.query_row("SELECT COUNT(*) FROM results", [], |row| row.get(0))?;
    let workorder_count: i64 =
        conn.query_row("SELECT COUNT(*) FROM workorders", [], |row| row.get(0))?;
    let worker_count: i64 = conn.query_row("SELECT COUNT(*) FROM workers", [], |row| row.get(0))?;
    let approval_count: i64 =
        conn.query_row("SELECT COUNT(*) FROM approvals", [], |row| row.get(0))?;
    let loop_run_count: i64 =
        conn.query_row("SELECT COUNT(*) FROM loop_runs", [], |row| row.get(0))?;
    let runner_run_count: i64 =
        conn.query_row("SELECT COUNT(*) FROM runner_runs", [], |row| row.get(0))?;
    let worker_thread_session_count: i64 =
        conn.query_row("SELECT COUNT(*) FROM worker_thread_sessions", [], |row| {
            row.get(0)
        })?;
    let scope_state_count: i64 =
        conn.query_row("SELECT COUNT(*) FROM scope_states", [], |row| row.get(0))?;
    Ok(json!({
        "status": "ok",
        "schema_version": schema_version.and_then(|value| value.parse::<i64>().ok()),
        "database": display_path(&dirs.database),
        "state_root": display_path(&dirs.state_root),
        "target_count": target_count,
        "result_count": result_count,
        "workorder_count": workorder_count,
        "worker_count": worker_count,
        "approval_count": approval_count,
        "loop_run_count": loop_run_count,
        "runner_run_count": runner_run_count,
        "worker_thread_session_count": worker_thread_session_count,
        "scope_state_count": scope_state_count,
    }))
}

pub fn db_migrate() -> Result<Value> {
    let conn = connect()?;
    let schema_version: Option<String> = conn
        .query_row(
            "SELECT value FROM metadata WHERE key = 'schema_version'",
            [],
            |row| row.get(0),
        )
        .optional()?;
    Ok(json!({
        "status": "migrated",
        "schema_version": schema_version.and_then(|value| value.parse::<i64>().ok()),
    }))
}

pub fn write_event(
    conn: &Connection,
    kind: &str,
    target_id: Option<&str>,
    workorder_id: Option<&str>,
    payload: &Value,
) -> Result<()> {
    conn.execute(
        "INSERT INTO events(kind, target_id, workorder_id, payload_json, created_at)
         VALUES (?1, ?2, ?3, ?4, ?5)",
        params![
            kind,
            target_id,
            workorder_id,
            serde_json::to_string(payload)?,
            now_iso()
        ],
    )?;
    Ok(())
}

pub fn ensure_target_exists(conn: &Connection, target_id: &str) -> Result<()> {
    let exists: Option<String> = conn
        .query_row(
            "SELECT id FROM targets WHERE id = ?1",
            params![target_id],
            |row| row.get(0),
        )
        .optional()?;
    if exists.is_none() {
        bail!("target is not registered: {target_id}");
    }
    Ok(())
}

fn required_string(payload: &Value, key: &str) -> Result<String> {
    let value = payload
        .get(key)
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .with_context(|| format!("result.{key} is required"))?;
    Ok(value.to_owned())
}

pub(crate) fn workorder_status_for_result(status: &str) -> &'static str {
    match status {
        "deployed"
        | "discovery_no_findings"
        | "fixed"
        | "production_deployed"
        | "push_completed"
        | "release_published"
        | "staging_deployed"
        | "threat_model"
        | "tests_passed" => "completed",
        "approval_required" | "safe_fix_candidate" => "needs_user",
        "deploy_blocked"
        | "failed"
        | "blocked"
        | "production_deploy_blocked"
        | "push_blocked"
        | "staging_deploy_blocked"
        | "stale_or_invalid" => "failed",
        _ => "result_submitted",
    }
}

fn result_allows_integration(status: &str) -> bool {
    matches!(status, "fixed" | "tests_passed")
}

fn workorder_requires_worktree_edit(kind: &str) -> bool {
    matches!(kind, "maintenance_fix" | "test_repair")
}

fn target_worktree_is_dirty(conn: &Connection, target_id: &str) -> bool {
    let path: Option<String> = conn
        .query_row(
            "SELECT worktree_path FROM targets WHERE id = ?1",
            params![target_id],
            |row| row.get(0),
        )
        .optional()
        .ok()
        .flatten();
    let Some(path) = path else {
        return true;
    };
    let path = PathBuf::from(path);
    if !path.is_dir() || !path.join(".git").exists() {
        return true;
    }
    let output = Command::new("git")
        .arg("-C")
        .arg(&path)
        .args(["status", "--porcelain=v1"])
        .output();
    match output {
        Ok(output) if output.status.success() => !output.stdout.is_empty(),
        _ => true,
    }
}

fn latest_workorder_kind(conn: &Connection, target_id: &str, workorder_id: &str) -> Result<String> {
    conn.query_row(
        "SELECT kind FROM workorders WHERE target_id = ?1 AND id = ?2",
        params![target_id, workorder_id],
        |row| row.get(0),
    )
    .with_context(|| format!("workorder {workorder_id} is missing for target {target_id}"))
}

fn runner_session_next_status(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
    result_status: &str,
    next_action: &str,
) -> Result<&'static str> {
    let kind = latest_workorder_kind(conn, target_id, workorder_id)?;
    if matches!(
        result_status,
        "blocked" | "approval_required" | "safe_fix_candidate"
    ) || next_action == "needs_user"
    {
        Ok("needs_user")
    } else if workorder_requires_worktree_edit(&kind)
        && (result_allows_integration(result_status) || target_worktree_is_dirty(conn, target_id))
    {
        Ok("waiting_integration")
    } else {
        Ok("idle")
    }
}

fn complete_worker_session_for_result(
    conn: &Connection,
    target_id: &str,
    runner_id: i64,
    workorder_id: &str,
    result_id: i64,
    result_status: &str,
    next_action: &str,
    now: &str,
) -> Result<Value> {
    let next_status =
        runner_session_next_status(conn, target_id, workorder_id, result_status, next_action)?;
    let changed = if next_status == "idle" {
        conn.execute(
            "UPDATE worker_thread_sessions
             SET status = 'idle',
                 current_runner_id = NULL,
                 last_result_id = ?1,
                 updated_at = ?2
             WHERE target_id = ?3 AND current_runner_id = ?4",
            params![result_id, now, target_id, runner_id],
        )?
    } else {
        conn.execute(
            "UPDATE worker_thread_sessions
             SET status = ?1,
                 last_result_id = ?2,
                 updated_at = ?3
             WHERE target_id = ?4 AND current_runner_id = ?5",
            params![next_status, result_id, now, target_id, runner_id],
        )?
    };
    Ok(json!({
        "status": next_status,
        "updated": changed,
    }))
}

fn command_path(command: &Value) -> Option<PathBuf> {
    command
        .pointer("/package/command_path")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(PathBuf::from)
}

fn sync_command_worker_session(
    command: &mut Value,
    session: &Value,
    result_id: i64,
    runner_id: i64,
) {
    let updated = session
        .get("updated")
        .and_then(Value::as_u64)
        .unwrap_or_default();
    if updated == 0 {
        return;
    }
    let status = session
        .get("status")
        .and_then(Value::as_str)
        .unwrap_or("idle");
    command["worker_thread_session"]["status"] = json!(status);
    command["worker_thread_session"]["last_result_id"] = json!(result_id);
    command["worker_thread_session"]["current_runner_id"] = if status == "idle" {
        Value::Null
    } else {
        json!(runner_id)
    };
}

fn complete_runners_for_result(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
    result: &Value,
    now: &str,
) -> Result<Value> {
    let result_id = result
        .get("id")
        .and_then(Value::as_i64)
        .context("result id is missing")?;
    let result_status = result
        .get("status")
        .and_then(Value::as_str)
        .context("result status is missing")?;
    let next_action = result
        .get("next_action")
        .and_then(Value::as_str)
        .context("result next_action is missing")?;
    let mut statement = conn.prepare(
        "SELECT id, status, command_json
         FROM runner_runs
         WHERE target_id = ?1
           AND workorder_id = ?2
           AND status IN ('handoff_pending', 'handoff_ready', 'handoff_started', 'completed_from_result')
         ORDER BY id",
    )?;
    let rows = statement.query_map(params![target_id, workorder_id], |row| {
        Ok((
            row.get::<_, i64>(0)?,
            row.get::<_, String>(1)?,
            row.get::<_, String>(2)?,
        ))
    })?;
    let mut runner_rows = Vec::new();
    for row in rows {
        runner_rows.push(row?);
    }

    let mut runners = Vec::new();
    for (runner_id, previous_status, command_text) in runner_rows {
        let mut command: Value = serde_json::from_str(&command_text).unwrap_or_else(|_| json!({}));
        let session = complete_worker_session_for_result(
            conn,
            target_id,
            runner_id,
            workorder_id,
            result_id,
            result_status,
            next_action,
            now,
        )?;
        command["handoff"]["status"] = json!("completed_from_result");
        command["handoff"]["completed_at"] = json!(now);
        command["handoff"]["ingested_result"] = result.clone();
        sync_command_worker_session(&mut command, &session, result_id, runner_id);
        conn.execute(
            "UPDATE runner_runs SET status = 'completed_from_result', command_json = ?1, updated_at = ?2
             WHERE target_id = ?3 AND id = ?4",
            params![
                serde_json::to_string(&command)?,
                now,
                target_id,
                runner_id
            ],
        )?;
        if let Some(path) = command_path(&command) {
            if let Some(parent) = path.parent() {
                fs::create_dir_all(parent)
                    .with_context(|| format!("failed to create {}", display_path(parent)))?;
            }
            fs::write(&path, serde_json::to_string_pretty(&command)?)
                .with_context(|| format!("failed to write {}", display_path(&path)))?;
        }
        write_event(
            conn,
            "runner_completed_from_result",
            Some(target_id),
            Some(workorder_id),
            &json!({
                "runner_id": runner_id,
                "previous_status": previous_status,
                "result_id": result_id,
                "session": session,
            }),
        )?;
        runners.push(json!({
            "runner_id": runner_id,
            "previous_status": previous_status,
            "status": "completed_from_result",
            "session": session,
        }));
    }
    Ok(json!({
        "status": "ok",
        "completed_count": runners.len(),
        "runners": runners,
    }))
}

fn result_scope_status(result_status: &str, next_action: &str) -> &'static str {
    match result_status {
        "discovery_no_findings" => "quiet",
        "discovery_findings" => "findings",
        "needs_more_investigation" => "needs_more_investigation",
        "blocked" | "approval_required" | "safe_fix_candidate" => "needs_user",
        "failed" | "stale_or_invalid" => "failed",
        _ if next_action == "needs_user" => "needs_user",
        _ => "observed",
    }
}

fn suggested_scope_action(result_status: &str, next_action: &str) -> &'static str {
    match (result_status, next_action) {
        ("discovery_findings", "create_followup_workorder")
        | ("needs_more_investigation", "create_followup_workorder") => "create_followup_workorder",
        (_, "needs_user") => "needs_user",
        ("discovery_no_findings", _) => "lower_priority",
        _ => "no_action",
    }
}

fn existing_scope_row(
    conn: &Connection,
    target_id: &str,
    scope_id: &str,
) -> Result<Option<(i64, i64, i64)>> {
    conn.query_row(
        "SELECT no_findings_streak, finding_count, total_runs
         FROM scope_states
         WHERE target_id = ?1 AND scope_id = ?2",
        params![target_id, scope_id],
        |row| {
            Ok((
                row.get::<_, i64>(0)?,
                row.get::<_, i64>(1)?,
                row.get::<_, i64>(2)?,
            ))
        },
    )
    .optional()
    .context("failed to query scope state")
}

fn update_scope_state_for_result(
    conn: &Connection,
    target_id: &str,
    workorder_id: &str,
    result_id: i64,
    result_status: &str,
    summary: &str,
    next_action: &str,
    result_payload: &Value,
    existing_workorder: Option<&(String, Value)>,
    now: &str,
) -> Result<Option<Value>> {
    let Some((kind, workorder_payload)) = existing_workorder else {
        return Ok(None);
    };
    if kind != "repo_discovery" && workorder_payload.get("scope").is_none() {
        return Ok(None);
    }
    let scope_id = workorder_payload
        .get("scope")
        .and_then(Value::as_str)
        .or_else(|| result_payload.get("scope").and_then(Value::as_str))
        .map(str::trim)
        .filter(|value| !value.is_empty());
    let Some(scope_id) = scope_id else {
        return Ok(None);
    };
    let last_scan_head = workorder_payload
        .get("target_head")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned);
    let (previous_no_findings, previous_findings, previous_runs) =
        existing_scope_row(conn, target_id, scope_id)?.unwrap_or((0, 0, 0));
    let no_findings_streak = if result_status == "discovery_no_findings" {
        previous_no_findings + 1
    } else {
        0
    };
    let finding_count = if matches!(
        result_status,
        "discovery_findings" | "needs_more_investigation"
    ) {
        previous_findings + 1
    } else {
        previous_findings
    };
    let total_runs = previous_runs + 1;
    let status = result_scope_status(result_status, next_action);
    let suggested_action = suggested_scope_action(result_status, next_action);
    let payload = json!({
        "scope_definition": workorder_payload.get("scope_definition").cloned().unwrap_or(Value::Null),
        "result_status": result_status,
        "next_action": next_action,
        "workorder_payload": workorder_payload,
    });
    conn.execute(
        "INSERT INTO scope_states(
             target_id, scope_id, status, last_scan_head, last_scan_at, last_result_id,
             last_workorder_id, no_findings_streak, finding_count, total_runs,
             last_summary, suggested_action, payload_json, created_at, updated_at
         )
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15)
         ON CONFLICT(target_id, scope_id) DO UPDATE SET
             status = excluded.status,
             last_scan_head = excluded.last_scan_head,
             last_scan_at = excluded.last_scan_at,
             last_result_id = excluded.last_result_id,
             last_workorder_id = excluded.last_workorder_id,
             no_findings_streak = excluded.no_findings_streak,
             finding_count = excluded.finding_count,
             total_runs = excluded.total_runs,
             last_summary = excluded.last_summary,
             suggested_action = excluded.suggested_action,
             payload_json = excluded.payload_json,
             updated_at = excluded.updated_at",
        params![
            target_id,
            scope_id,
            status,
            last_scan_head,
            now,
            result_id,
            workorder_id,
            no_findings_streak,
            finding_count,
            total_runs,
            summary,
            suggested_action,
            serde_json::to_string(&payload)?,
            now,
            now,
        ],
    )?;
    Ok(Some(json!({
        "status": "updated",
        "target_id": target_id,
        "scope_id": scope_id,
        "scope_status": status,
        "last_result_id": result_id,
        "last_workorder_id": workorder_id,
        "no_findings_streak": no_findings_streak,
        "finding_count": finding_count,
        "total_runs": total_runs,
        "suggested_action": suggested_action,
    })))
}

pub fn submit_result(conn: &mut Connection, target_id: &str, payload: Value) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let workorder_id = required_string(&payload, "workorder_id")?;
    let status = required_string(&payload, "status")?;
    let summary = required_string(&payload, "summary")?;
    let next_action = required_string(&payload, "next_action")?;
    if !RESULT_STATUSES.contains(&status.as_str()) {
        bail!("unsupported result status: {status}");
    }
    let now = now_iso();
    let workorder_status = workorder_status_for_result(&status);
    let encoded = serde_json::to_string(&payload)?;
    let tx = conn.transaction()?;
    let existing_workorder: Option<(String, Value)> = tx
        .query_row(
            "SELECT kind, payload_json FROM workorders WHERE target_id = ?1 AND id = ?2",
            params![target_id, workorder_id],
            |row| {
                let payload_text: String = row.get(1)?;
                let payload = serde_json::from_str(&payload_text).unwrap_or_else(|_| json!({}));
                Ok((row.get::<_, String>(0)?, payload))
            },
        )
        .optional()?;
    tx.execute(
        "INSERT INTO workorders(id, target_id, kind, status, title, payload_json, created_at, updated_at)
         VALUES (?1, ?2, 'external_result', ?3, ?4, ?5, ?6, ?7)
         ON CONFLICT(id, target_id) DO UPDATE SET
             status = excluded.status,
             payload_json = excluded.payload_json,
             updated_at = excluded.updated_at",
        params![
            workorder_id,
            target_id,
            workorder_status,
            format!("Result for {workorder_id}"),
            encoded,
            now,
            now,
        ],
    )?;
    tx.execute(
        "INSERT INTO results(target_id, workorder_id, status, summary, next_action, payload_json, created_at)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
        params![target_id, workorder_id, status, summary, next_action, encoded, now],
    )?;
    let result_id = tx.last_insert_rowid();
    let result = json!({
        "id": result_id,
        "status": status.clone(),
        "summary": summary.clone(),
        "next_action": next_action.clone(),
        "created_at": now,
    });
    let scope_state = update_scope_state_for_result(
        &tx,
        target_id,
        &workorder_id,
        result_id,
        &status,
        &summary,
        &next_action,
        &payload,
        existing_workorder.as_ref(),
        &now,
    )?;
    let runner_completion =
        complete_runners_for_result(&tx, target_id, &workorder_id, &result, &now)?;
    write_event(
        &tx,
        "result_submitted",
        Some(target_id),
        Some(&workorder_id),
        &json!({
            "result_id": result_id,
            "status": status,
            "next_action": next_action,
            "scope_state": scope_state,
            "runner_completion": runner_completion,
        }),
    )?;
    tx.commit()?;
    Ok(json!({
        "status": "recorded",
        "target_id": target_id,
        "workorder_id": workorder_id,
        "result_id": result_id,
        "result_status": status,
        "workorder_status": workorder_status,
        "scope_state": scope_state,
        "runner_completion": runner_completion,
    }))
}

pub fn list_results(conn: &Connection, target_id: &str) -> Result<Value> {
    ensure_target_exists(conn, target_id)?;
    let mut statement = conn.prepare(
        "SELECT id, target_id, workorder_id, status, summary, next_action, created_at
         FROM results
         WHERE target_id = ?1
         ORDER BY id",
    )?;
    let rows = statement.query_map(params![target_id], |row| {
        Ok(json!({
            "id": row.get::<_, i64>(0)?,
            "target_id": row.get::<_, String>(1)?,
            "workorder_id": row.get::<_, String>(2)?,
            "status": row.get::<_, String>(3)?,
            "summary": row.get::<_, String>(4)?,
            "next_action": row.get::<_, String>(5)?,
            "created_at": row.get::<_, String>(6)?,
        }))
    })?;
    let mut results = Vec::new();
    for row in rows {
        results.push(row?);
    }
    Ok(json!({"status": "ok", "target_id": target_id, "results": results}))
}
