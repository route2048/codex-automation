use crate::app_dirs::{display_path, ensure_app_dirs};
use crate::storage::{connect, now_iso, write_event};
use anyhow::{bail, Context, Result};
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

const WORKSPACE_CONFIG: &str = "codex-automation.toml";
const SUPERVISOR_STATE: &str = "control-plane-state.toml";
const CONTROL_WORKSPACE_README: &str = include_str!("../templates/control-workspace/README.md");
const CONTROL_WORKSPACE_AGENTS: &str = include_str!("../templates/control-workspace/AGENTS.md");
const CONTROL_WORKSPACE_GITIGNORE: &str = "worktrees/\n";
const DEFAULT_WORKER_TEMPLATES: &[(&str, &str)] = &[
    (
        "control-plane.toml",
        include_str!("../templates/control-workspace/workers/control-plane.toml"),
    ),
    (
        "repo-maintainer.toml",
        include_str!("../templates/control-workspace/workers/repo-maintainer.toml"),
    ),
    (
        "ops-analyst.toml",
        include_str!("../templates/control-workspace/workers/ops-analyst.toml"),
    ),
    (
        "release-manager.toml",
        include_str!("../templates/control-workspace/workers/release-manager.toml"),
    ),
    (
        "deploy-manager.example.toml",
        include_str!("../templates/control-workspace/workers/deploy-manager.example.toml"),
    ),
];

fn toml_quote(value: &str) -> String {
    format!("\"{}\"", value.replace('\\', "\\\\").replace('"', "\\\""))
}

fn toml_string_array(values: &[&str]) -> String {
    let quoted: Vec<String> = values.iter().map(|value| toml_quote(value)).collect();
    format!("[{}]", quoted.join(", "))
}

pub fn slugify_id(value: &str) -> String {
    let mut slug = String::new();
    let mut previous_dash = false;
    for ch in value.trim().to_ascii_lowercase().chars() {
        let mapped = if ch.is_ascii_alphanumeric() || ch == '_' || ch == '.' {
            Some(ch)
        } else if ch == '-' || ch.is_ascii_whitespace() {
            Some('-')
        } else {
            Some('-')
        };
        if let Some(next) = mapped {
            if next == '-' {
                if !previous_dash {
                    slug.push(next);
                }
                previous_dash = true;
            } else {
                slug.push(next);
                previous_dash = false;
            }
        }
    }
    let trimmed = slug.trim_matches(&['-', '.', '_'][..]).to_owned();
    if trimmed.is_empty() {
        "workspace".to_owned()
    } else {
        trimmed
    }
}

pub fn validate_target_id(target_id: &str) -> Result<()> {
    let mut chars = target_id.chars();
    let Some(first) = chars.next() else {
        bail!("invalid target id: {target_id}");
    };
    if !first.is_ascii_alphanumeric() {
        bail!("invalid target id: {target_id}");
    }
    if !chars.all(|ch| ch.is_ascii_alphanumeric() || ch == '_' || ch == '.' || ch == '-') {
        bail!("invalid target id: {target_id}");
    }
    Ok(())
}

fn workspace_config_path(workspace: &Path) -> PathBuf {
    workspace.join(WORKSPACE_CONFIG)
}

fn supervisor_state_path(workspace: &Path) -> PathBuf {
    workspace.join(SUPERVISOR_STATE)
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
struct SupervisorStateFile {
    version: u32,
    #[serde(default)]
    updated_at: String,
    #[serde(default)]
    targets: Vec<SupervisorTargetState>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct SupervisorTargetState {
    target_id: String,
    control_plane_thread_id: String,
    heartbeat_automation_id: String,
    generation: u64,
    status: String,
    source: String,
    installed_at: String,
    updated_at: String,
    #[serde(default)]
    retired_thread_ids: Vec<String>,
    #[serde(default)]
    retired_automation_ids: Vec<String>,
}

fn default_supervisor_state() -> SupervisorStateFile {
    SupervisorStateFile {
        version: 1,
        updated_at: now_iso(),
        targets: Vec::new(),
    }
}

fn read_supervisor_state(workspace: &Path) -> Result<SupervisorStateFile> {
    let path = supervisor_state_path(workspace);
    if !path.exists() {
        return Ok(default_supervisor_state());
    }
    let text = fs::read_to_string(&path)
        .with_context(|| format!("failed to read {}", display_path(&path)))?;
    let mut state: SupervisorStateFile = toml::from_str(&text)
        .with_context(|| format!("supervisor state is invalid: {}", display_path(&path)))?;
    if state.version == 0 {
        state.version = 1;
    }
    Ok(state)
}

fn write_supervisor_state(workspace: &Path, state: &SupervisorStateFile) -> Result<()> {
    let path = supervisor_state_path(workspace);
    let text = toml::to_string_pretty(state)
        .with_context(|| format!("failed to serialize {}", display_path(&path)))?;
    fs::write(&path, text).with_context(|| format!("failed to write {}", display_path(&path)))?;
    Ok(())
}

fn push_unique(values: &mut Vec<String>, value: &str) {
    if !value.is_empty() && !values.iter().any(|existing| existing == value) {
        values.push(value.to_owned());
    }
}

fn workspace_id_from_config(workspace: &Path) -> Result<String> {
    let path = workspace_config_path(workspace);
    let text = fs::read_to_string(&path).with_context(|| {
        format!(
            "not a codex-automation workspace: {}",
            display_path(workspace)
        )
    })?;
    let value: toml::Value = text
        .parse()
        .with_context(|| format!("workspace config is invalid: {}", display_path(&path)))?;
    let workspace_id = value
        .get("workspace")
        .and_then(|section| section.get("id"))
        .and_then(toml::Value::as_str)
        .filter(|value| !value.is_empty())
        .with_context(|| format!("workspace id is missing in {}", display_path(&path)))?;
    Ok(workspace_id.to_owned())
}

fn workspace_readme(workspace_name: &str) -> String {
    CONTROL_WORKSPACE_README.replace("{{workspace_name}}", workspace_name)
}

fn workspace_config_text(
    workspace_id: &str,
    workspace_name: &str,
    workspace: &Path,
) -> Result<String> {
    let dirs = ensure_app_dirs()?;
    let workspace_worktrees = workspace.join("worktrees");
    Ok([
        "version = 1".to_owned(),
        String::new(),
        "[workspace]".to_owned(),
        format!("id = {}", toml_quote(workspace_id)),
        format!("name = {}", toml_quote(workspace_name)),
        format!("path = {}", toml_quote(&display_path(workspace))),
        String::new(),
        "[workspace_paths]".to_owned(),
        format!(
            "worktrees = {}",
            toml_quote(&display_path(&workspace_worktrees))
        ),
        format!(
            "reports = {}",
            toml_quote(&display_path(&workspace.join("reports")))
        ),
        String::new(),
        "[app_state]".to_owned(),
        format!("root = {}", toml_quote(&display_path(&dirs.state_root))),
        format!("database = {}", toml_quote(&display_path(&dirs.database))),
        format!("logs = {}", toml_quote(&display_path(&dirs.logs))),
        format!("artifacts = {}", toml_quote(&display_path(&dirs.artifacts))),
        format!("backups = {}", toml_quote(&display_path(&dirs.backups))),
        String::new(),
    ]
    .join("\n"))
}

fn write_text_if_missing(path: &Path, text: &str) -> Result<()> {
    if !path.exists() {
        fs::write(path, text).with_context(|| format!("failed to write {}", display_path(path)))?;
    }
    Ok(())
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

fn git_root(path: &Path) -> Option<PathBuf> {
    run_git(path, &["rev-parse", "--show-toplevel"])
        .ok()
        .filter(|value| !value.is_empty())
        .map(PathBuf::from)
}

fn remote_default_branch(path: &Path) -> Option<String> {
    let symbolic = run_git(path, &["symbolic-ref", "refs/remotes/origin/HEAD"]).ok()?;
    symbolic
        .strip_prefix("refs/remotes/origin/")
        .filter(|value| !value.trim().is_empty())
        .map(str::to_owned)
}

fn remote_tracking_branch(path: &Path) -> Option<String> {
    run_git(
        path,
        &["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
    )
    .ok()
    .filter(|value| !value.trim().is_empty())
}

fn integration_questions() -> Vec<&'static str> {
    vec![
        "Which branch should codex-automation advance in the canonical source repository?",
        "Should automatic integration be fast-forward only, cherry-pick, patch-apply, or disabled?",
        "Should integration stop whenever the canonical repository has uncommitted changes?",
        "Which commands must pass before an automatic integration is allowed?",
        "Should pushing stay disabled, require explicit approval, or be allowed by policy?",
    ]
}

fn high_risk_path_patterns() -> Vec<&'static str> {
    vec![
        "auth",
        "authentication",
        "billing",
        "payments",
        "security",
        "secrets",
        "deploy",
        "deployment",
        "migrations",
        "migration",
        ".env",
        "package.json",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "Cargo.toml",
        "Cargo.lock",
    ]
}

pub fn integration_policy_discovery(repo_path: &Path) -> Value {
    let current_branch = run_git(repo_path, &["branch", "--show-current"]).unwrap_or_default();
    let origin_head = remote_default_branch(repo_path);
    let upstream = remote_tracking_branch(repo_path);
    let head = run_git(repo_path, &["rev-parse", "HEAD"]).ok();
    let status_text =
        run_git(repo_path, &["status", "--porcelain=v1"]).unwrap_or_else(|_| String::new());
    let canonical_branch = if !current_branch.trim().is_empty() {
        current_branch.clone()
    } else {
        origin_head.clone().unwrap_or_default()
    };
    let canonical_branch_source = if !current_branch.trim().is_empty() {
        "current_branch"
    } else if origin_head.is_some() {
        "origin_head"
    } else {
        "unresolved"
    };
    json!({
        "status": "discovered",
        "git": {
            "current_branch": current_branch,
            "origin_head": origin_head,
            "upstream": upstream,
            "head": head,
            "dirty": !status_text.trim().is_empty(),
        },
        "policy": {
            "auto_merge": false,
            "auto_commit": true,
            "mode": "fast_forward_only",
            "canonical_branch": canonical_branch,
            "canonical_branch_source": canonical_branch_source,
            "canonical_dirty_policy": "block",
            "worker_base": "canonical_head",
            "push_policy": "never",
            "requires_user_confirmation": true,
            "required_tests": [],
            "high_risk_path_patterns": high_risk_path_patterns(),
        },
        "questions": integration_questions(),
    })
}

fn integration_policy_text(repo_path: &Path) -> String {
    let discovery = integration_policy_discovery(repo_path);
    let policy = discovery.get("policy").unwrap_or(&Value::Null);
    let git = discovery.get("git").unwrap_or(&Value::Null);
    let canonical_branch = policy
        .get("canonical_branch")
        .and_then(Value::as_str)
        .unwrap_or("");
    let canonical_branch_source = policy
        .get("canonical_branch_source")
        .and_then(Value::as_str)
        .unwrap_or("unresolved");
    let current_branch = git
        .get("current_branch")
        .and_then(Value::as_str)
        .unwrap_or("");
    let origin_head = git.get("origin_head").and_then(Value::as_str).unwrap_or("");
    let upstream = git.get("upstream").and_then(Value::as_str).unwrap_or("");
    let head = git.get("head").and_then(Value::as_str).unwrap_or("");
    let dirty = git.get("dirty").and_then(Value::as_bool).unwrap_or(false);
    [
        "[integration_policy]".to_owned(),
        "# Generated during target setup. Confirm these values before enabling auto_merge."
            .to_owned(),
        "auto_merge = false".to_owned(),
        "auto_commit = true".to_owned(),
        "mode = \"fast_forward_only\"".to_owned(),
        format!("canonical_branch = {}", toml_quote(canonical_branch)),
        format!(
            "canonical_branch_source = {}",
            toml_quote(canonical_branch_source)
        ),
        "canonical_dirty_policy = \"block\"".to_owned(),
        "worker_base = \"canonical_head\"".to_owned(),
        "push_policy = \"never\"".to_owned(),
        "requires_user_confirmation = true".to_owned(),
        "required_tests = []".to_owned(),
        format!(
            "high_risk_path_patterns = {}",
            toml_string_array(&high_risk_path_patterns())
        ),
        String::new(),
        "[integration_discovery]".to_owned(),
        format!("current_branch = {}", toml_quote(current_branch)),
        format!("origin_head = {}", toml_quote(origin_head)),
        format!("upstream = {}", toml_quote(upstream)),
        format!("head = {}", toml_quote(head)),
        format!("dirty = {dirty}"),
        format!(
            "questions = {}",
            toml_string_array(&integration_questions())
        ),
        String::new(),
    ]
    .join("\n")
}

pub fn ensure_workspace_project_boundary(path: &Path) -> Result<Value> {
    let workspace = path
        .expand_home()
        .with_context(|| format!("failed to resolve workspace path {}", display_path(path)))?;
    fs::create_dir_all(&workspace)
        .with_context(|| format!("failed to create {}", display_path(&workspace)))?;
    let canonical_workspace = workspace.canonicalize().with_context(|| {
        format!(
            "failed to canonicalize control workspace {}",
            display_path(&workspace)
        )
    })?;
    let existing_root = git_root(&canonical_workspace);
    let existing_root_is_workspace = existing_root
        .as_ref()
        .and_then(|root| root.canonicalize().ok())
        .map(|root| root == canonical_workspace)
        .unwrap_or(false);
    if existing_root_is_workspace {
        return Ok(json!({
            "status": "ok",
            "mode": "existing_git_root",
            "workspace": display_path(&canonical_workspace),
            "git_root": display_path(&canonical_workspace),
        }));
    }

    let output = Command::new("git")
        .arg("init")
        .arg("-q")
        .current_dir(&canonical_workspace)
        .output()
        .with_context(|| "failed to run git init for control workspace project boundary")?;
    if !output.status.success() {
        bail!(
            "failed to initialize control workspace as a Git root: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }

    Ok(json!({
        "status": "initialized",
        "mode": "git_root",
        "workspace": display_path(&canonical_workspace),
        "git_root": display_path(&canonical_workspace),
        "previous_git_root": existing_root.map(|root| display_path(&root)),
        "reason": "control workspaces are Codex App project roots and must not be absorbed into a parent workspace project",
    }))
}

fn existing_entries(path: &Path) -> Result<Vec<String>> {
    if !path.exists() {
        return Ok(Vec::new());
    }
    let mut entries = Vec::new();
    for entry in fs::read_dir(path)
        .with_context(|| format!("failed to read directory {}", display_path(path)))?
    {
        let entry = entry?;
        entries.push(entry.file_name().to_string_lossy().into_owned());
    }
    entries.sort();
    Ok(entries)
}

pub fn workspace_destination_status(path: &Path) -> Result<Value> {
    let workspace = path
        .expand_home()
        .with_context(|| format!("failed to resolve workspace path {}", display_path(path)))?;
    let config_path = workspace_config_path(&workspace);
    let entries = existing_entries(&workspace)?;
    let exists = workspace.exists();
    let config_exists = config_path.exists();
    let has_entries = !entries.is_empty();
    let repo_like = entries.iter().any(|entry| {
        matches!(
            entry.as_str(),
            ".git" | "Cargo.toml" | "package.json" | "pyproject.toml" | "src" | "crates" | "apps"
        )
    });
    let collision = exists && !config_exists && has_entries;
    let reason = if collision && repo_like {
        Some("existing_directory_looks_like_source_repo")
    } else if collision {
        Some("existing_non_empty_directory_without_codex_automation_config")
    } else {
        None
    };
    Ok(json!({
        "path": display_path(&workspace),
        "exists": exists,
        "config_path": display_path(&config_path),
        "config_exists": config_exists,
        "entry_count": entries.len(),
        "sample_entries": entries.into_iter().take(12).collect::<Vec<_>>(),
        "repo_like": repo_like,
        "collision": collision,
        "reason": reason,
        "suggestion": if collision {
            Some("Choose an empty/generated control workspace directory, or pass --overwrite-workspace only after confirming this directory is not a source repository.")
        } else {
            None
        },
    }))
}

fn ensure_workspace_destination_safe(workspace: &Path, overwrite: bool) -> Result<()> {
    let status = workspace_destination_status(workspace)?;
    if status
        .get("collision")
        .and_then(serde_json::Value::as_bool)
        .unwrap_or(false)
        && !overwrite
    {
        bail!(
            "refusing to initialize control workspace in a non-empty directory without codex-automation.toml: {}\nreason: {}\nsuggestion: {}",
            status
                .get("path")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("<unknown>"),
            status
                .get("reason")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("workspace_collision"),
            status
                .get("suggestion")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("choose another workspace path"),
        );
    }
    Ok(())
}

pub fn initialize_workspace(path: &Path, name: Option<&str>, overwrite: bool) -> Result<Value> {
    let workspace = path
        .expand_home()
        .with_context(|| format!("failed to resolve workspace path {}", display_path(path)))?;
    let workspace_name = name.unwrap_or_else(|| {
        workspace
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("codex-automation")
    });
    let workspace_id = slugify_id(workspace_name);
    let config_path = workspace_config_path(&workspace);
    ensure_workspace_destination_safe(&workspace, overwrite)?;
    fs::create_dir_all(workspace.join("targets"))?;
    fs::create_dir_all(workspace.join("workers"))?;
    fs::create_dir_all(workspace.join("worktrees"))?;
    fs::create_dir_all(workspace.join("reports"))?;
    if config_path.exists() && !overwrite {
        bail!(
            "workspace config already exists: {}",
            display_path(&config_path)
        );
    }
    fs::write(
        &config_path,
        workspace_config_text(&workspace_id, workspace_name, &workspace)?,
    )?;
    write_text_if_missing(
        &workspace.join("README.md"),
        &workspace_readme(workspace_name),
    )?;
    write_text_if_missing(&workspace.join("AGENTS.md"), CONTROL_WORKSPACE_AGENTS)?;
    write_text_if_missing(&workspace.join(".gitignore"), CONTROL_WORKSPACE_GITIGNORE)?;
    if !supervisor_state_path(&workspace).exists() {
        write_supervisor_state(&workspace, &default_supervisor_state())?;
    }
    for (file_name, text) in DEFAULT_WORKER_TEMPLATES {
        write_text_if_missing(&workspace.join("workers").join(file_name), text)?;
    }
    let project_boundary = ensure_workspace_project_boundary(&workspace)?;
    let now = now_iso();
    let conn = connect()?;
    conn.execute(
        "INSERT INTO workspaces(id, path, name, created_at, updated_at)
         VALUES (?1, ?2, ?3, ?4, ?5)
         ON CONFLICT(id) DO UPDATE SET
             path = excluded.path,
             name = excluded.name,
             updated_at = excluded.updated_at",
        params![
            workspace_id,
            display_path(&workspace),
            workspace_name,
            now,
            now
        ],
    )?;
    write_event(
        &conn,
        "workspace_initialized",
        None,
        None,
        &json!({"workspace_id": workspace_id, "workspace": display_path(&workspace)}),
    )?;
    Ok(json!({
        "status": "initialized",
        "workspace_id": workspace_id,
        "workspace": display_path(&workspace),
        "config_path": display_path(&config_path),
        "supervisor_state_path": display_path(&supervisor_state_path(&workspace)),
        "project_boundary": project_boundary,
        "app_state": ensure_app_dirs()?.as_json(),
    }))
}

fn ensure_workspace_registered(conn: &Connection, workspace: &Path) -> Result<String> {
    let workspace_id = workspace_id_from_config(workspace)?;
    let path = workspace_config_path(workspace);
    let text = fs::read_to_string(&path)?;
    let value: toml::Value = text.parse()?;
    let name = value
        .get("workspace")
        .and_then(|section| section.get("name"))
        .and_then(toml::Value::as_str)
        .unwrap_or(&workspace_id);
    let now = now_iso();
    conn.execute(
        "INSERT INTO workspaces(id, path, name, created_at, updated_at)
         VALUES (?1, ?2, ?3, ?4, ?5)
         ON CONFLICT(id) DO UPDATE SET
             path = excluded.path,
             name = excluded.name,
             updated_at = excluded.updated_at",
        params![workspace_id, display_path(workspace), name, now, now],
    )?;
    Ok(workspace_id)
}

pub fn workspace_status(path: &Path) -> Result<Value> {
    let workspace = path.expand_home()?;
    let workspace_id = workspace_id_from_config(&workspace)?;
    let supervisor = supervisor_status(&workspace, None)?;
    let conn = connect()?;
    let registered: Option<String> = conn
        .query_row(
            "SELECT id FROM workspaces WHERE id = ?1",
            params![workspace_id],
            |row| row.get(0),
        )
        .optional()?;
    let mut statement = conn.prepare(
        "SELECT id, workspace_id, repo_path, worktree_path, profile, status, created_at, updated_at
         FROM targets WHERE workspace_id = ?1 ORDER BY id",
    )?;
    let rows = statement.query_map(params![workspace_id], |row| {
        Ok(json!({
            "id": row.get::<_, String>(0)?,
            "workspace_id": row.get::<_, String>(1)?,
            "repo_path": row.get::<_, String>(2)?,
            "worktree_path": row.get::<_, String>(3)?,
            "profile": row.get::<_, String>(4)?,
            "status": row.get::<_, String>(5)?,
            "created_at": row.get::<_, String>(6)?,
            "updated_at": row.get::<_, String>(7)?,
        }))
    })?;
    let mut targets = Vec::new();
    for row in rows {
        targets.push(row?);
    }
    Ok(json!({
        "status": "ok",
        "workspace_id": workspace_id,
        "workspace": display_path(&workspace),
        "registered": registered.is_some(),
        "targets": targets,
        "supervisor": supervisor,
    }))
}

pub fn supervisor_status(workspace: &Path, target_id: Option<&str>) -> Result<Value> {
    let workspace = workspace.expand_home()?;
    let workspace_id = workspace_id_from_config(&workspace)?;
    let path = supervisor_state_path(&workspace);
    let exists = path.exists();
    let state = read_supervisor_state(&workspace)?;
    let targets: Vec<Value> = state
        .targets
        .iter()
        .filter(|entry| {
            target_id
                .map(|requested| requested == entry.target_id)
                .unwrap_or(true)
        })
        .map(|entry| {
            json!({
                "target_id": entry.target_id,
                "control_plane_thread_id": entry.control_plane_thread_id,
                "heartbeat_automation_id": entry.heartbeat_automation_id,
                "generation": entry.generation,
                "status": entry.status,
                "source": entry.source,
                "installed_at": entry.installed_at,
                "updated_at": entry.updated_at,
                "retired_thread_ids": entry.retired_thread_ids,
                "retired_automation_ids": entry.retired_automation_ids,
            })
        })
        .collect();
    Ok(json!({
        "status": "ok",
        "workspace_id": workspace_id,
        "workspace": display_path(&workspace),
        "state_path": display_path(&path),
        "state_exists": exists,
        "version": state.version,
        "updated_at": state.updated_at,
        "targets": targets,
    }))
}

pub fn install_supervisor(
    workspace: &Path,
    target_id: &str,
    thread_id: &str,
    automation_id: &str,
    status: &str,
    source: &str,
) -> Result<Value> {
    validate_target_id(target_id)?;
    if thread_id.trim().is_empty() {
        bail!("--thread-id is required");
    }
    if automation_id.trim().is_empty() {
        bail!("--automation-id is required");
    }
    let workspace = workspace.expand_home()?;
    let workspace_id = workspace_id_from_config(&workspace)?;
    let mut state = read_supervisor_state(&workspace)?;
    let now = now_iso();
    state.version = 1;
    state.updated_at = now.clone();
    let mut retired_thread_ids = Vec::new();
    let mut retired_automation_ids = Vec::new();
    let mut generation = 1;
    let mut installed_at = now.clone();
    state.targets.retain(|entry| {
        if entry.target_id == target_id {
            generation = entry.generation.saturating_add(1);
            installed_at = entry.installed_at.clone();
            retired_thread_ids = entry.retired_thread_ids.clone();
            retired_automation_ids = entry.retired_automation_ids.clone();
            if entry.control_plane_thread_id != thread_id {
                push_unique(&mut retired_thread_ids, &entry.control_plane_thread_id);
            }
            if entry.heartbeat_automation_id != automation_id {
                push_unique(&mut retired_automation_ids, &entry.heartbeat_automation_id);
            }
            false
        } else {
            true
        }
    });
    state.targets.push(SupervisorTargetState {
        target_id: target_id.to_owned(),
        control_plane_thread_id: thread_id.to_owned(),
        heartbeat_automation_id: automation_id.to_owned(),
        generation,
        status: status.to_owned(),
        source: source.to_owned(),
        installed_at,
        updated_at: now,
        retired_thread_ids,
        retired_automation_ids,
    });
    state.targets.sort_by(|left, right| {
        left.target_id
            .cmp(&right.target_id)
            .then(left.generation.cmp(&right.generation))
    });
    write_supervisor_state(&workspace, &state)?;
    let status = supervisor_status(&workspace, Some(target_id))?;
    Ok(json!({
        "status": "installed",
        "workspace_id": workspace_id,
        "target_id": target_id,
        "state_path": display_path(&supervisor_state_path(&workspace)),
        "supervisor": status,
    }))
}

fn target_config_text(
    target_id: &str,
    repo_path: &Path,
    workspace_id: &str,
    profile: &str,
    worktree_path: &Path,
) -> Result<String> {
    let dirs = ensure_app_dirs()?;
    Ok([
        "version = 1".to_owned(),
        String::new(),
        "[target]".to_owned(),
        format!("id = {}", toml_quote(target_id)),
        format!("workspace_id = {}", toml_quote(workspace_id)),
        format!("repo_path = {}", toml_quote(&display_path(repo_path))),
        format!(
            "worktree_path = {}",
            toml_quote(&display_path(worktree_path))
        ),
        format!("profile = {}", toml_quote(profile)),
        "custom_instructions = \"\"\"".to_owned(),
        "Follow the target repository AGENTS.md files from the shared worktree.".to_owned(),
        "Use the shared worktree path for reading and edits; do not edit repo_path directly.".to_owned(),
        "Keep work scoped to the active workorder.".to_owned(),
        "Record completion through `codex-automation result submit`; do not edit app-state by hand.".to_owned(),
        "\"\"\"".to_owned(),
        String::new(),
        "[app_state]".to_owned(),
        format!("root = {}", toml_quote(&display_path(&dirs.state_root))),
        format!("database = {}", toml_quote(&display_path(&dirs.database))),
        format!("logs = {}", toml_quote(&display_path(&dirs.logs))),
        format!("artifacts = {}", toml_quote(&display_path(&dirs.artifacts))),
        String::new(),
        integration_policy_text(repo_path),
    ]
    .join("\n"))
}

pub fn add_target(
    workspace: &Path,
    target_id: &str,
    repo_path: &Path,
    profile: &str,
) -> Result<Value> {
    validate_target_id(target_id)?;
    let repo = repo_path.expand_home()?;
    if !repo.is_dir() {
        bail!("target repo does not exist: {}", display_path(repo_path));
    }
    let workspace = workspace.expand_home()?;
    ensure_app_dirs()?;
    let worktree_path = workspace.join("worktrees").join(target_id);
    let target_config_path = workspace.join("targets").join(format!("{target_id}.toml"));
    let now = now_iso();
    let conn = connect()?;
    let workspace_id = ensure_workspace_registered(&conn, &workspace)?;
    conn.execute(
        "INSERT INTO targets(id, workspace_id, repo_path, worktree_path, profile, status, created_at, updated_at)
         VALUES (?1, ?2, ?3, ?4, ?5, 'registered', ?6, ?7)
         ON CONFLICT(id) DO UPDATE SET
             workspace_id = excluded.workspace_id,
             repo_path = excluded.repo_path,
             worktree_path = excluded.worktree_path,
             profile = excluded.profile,
             status = 'registered',
             updated_at = excluded.updated_at",
        params![
            target_id,
            workspace_id,
            display_path(&repo),
            display_path(&worktree_path),
            profile,
            now,
            now,
        ],
    )?;
    write_event(
        &conn,
        "target_registered",
        Some(target_id),
        None,
        &json!({"workspace_id": workspace_id, "repo_path": display_path(&repo), "profile": profile}),
    )?;
    fs::create_dir_all(
        target_config_path
            .parent()
            .context("target config path has no parent")?,
    )?;
    fs::write(
        &target_config_path,
        target_config_text(target_id, &repo, &workspace_id, profile, &worktree_path)?,
    )?;
    let integration = integration_policy_discovery(&repo);
    Ok(json!({
        "status": "registered",
        "target_id": target_id,
        "workspace": display_path(&workspace),
        "repo_path": display_path(&repo),
        "target_config_path": display_path(&target_config_path),
        "worktree_path": display_path(&worktree_path),
        "runtime_state_location": "app_state",
        "worktree_location": "control_workspace",
        "integration": integration,
    }))
}

pub fn list_targets(workspace: Option<&Path>) -> Result<Value> {
    let conn = connect()?;
    let (workspace_id, query, params_value): (Option<String>, &str, Option<String>) = if let Some(
        workspace,
    ) =
        workspace
    {
        let resolved = workspace.expand_home()?;
        let workspace_id = workspace_id_from_config(&resolved)?;
        (
            Some(workspace_id.clone()),
            "SELECT id, workspace_id, repo_path, worktree_path, profile, status, created_at, updated_at
             FROM targets WHERE workspace_id = ?1 ORDER BY id",
            Some(workspace_id),
        )
    } else {
        (
            None,
            "SELECT id, workspace_id, repo_path, worktree_path, profile, status, created_at, updated_at
             FROM targets ORDER BY id",
            None,
        )
    };
    let mut statement = conn.prepare(query)?;
    let map_row = |row: &rusqlite::Row<'_>| {
        Ok(json!({
            "id": row.get::<_, String>(0)?,
            "workspace_id": row.get::<_, String>(1)?,
            "repo_path": row.get::<_, String>(2)?,
            "worktree_path": row.get::<_, String>(3)?,
            "profile": row.get::<_, String>(4)?,
            "status": row.get::<_, String>(5)?,
            "created_at": row.get::<_, String>(6)?,
            "updated_at": row.get::<_, String>(7)?,
        }))
    };
    let mut targets = Vec::new();
    if let Some(value) = params_value {
        for row in statement.query_map(params![value], map_row)? {
            targets.push(row?);
        }
    } else {
        for row in statement.query_map([], map_row)? {
            targets.push(row?);
        }
    }
    Ok(json!({"status": "ok", "workspace_id": workspace_id, "targets": targets}))
}

pub fn target_status(target_id: &str) -> Result<Value> {
    let conn = connect()?;
    let target: Option<Value> = conn
        .query_row(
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
        .optional()?;
    let Some(mut payload) = target else {
        bail!("target is not registered: {target_id}");
    };
    let result_count: i64 = conn.query_row(
        "SELECT COUNT(*) FROM results WHERE target_id = ?1",
        params![target_id],
        |row| row.get(0),
    )?;
    let workorder_count: i64 = conn.query_row(
        "SELECT COUNT(*) FROM workorders WHERE target_id = ?1",
        params![target_id],
        |row| row.get(0),
    )?;
    let object = payload
        .as_object_mut()
        .context("target payload is not an object")?;
    object.insert("status".to_owned(), json!("ok"));
    object.insert("target_id".to_owned(), json!(target_id));
    object.insert("result_count".to_owned(), json!(result_count));
    object.insert("workorder_count".to_owned(), json!(workorder_count));
    Ok(payload)
}

trait ExpandHome {
    fn expand_home(&self) -> Result<PathBuf>;
}

impl ExpandHome for Path {
    fn expand_home(&self) -> Result<PathBuf> {
        let raw = self.to_string_lossy();
        if raw == "~" || raw.starts_with("~/") {
            let home = std::env::var_os("HOME").context("HOME is required for ~ expansion")?;
            let suffix = raw.strip_prefix("~/").unwrap_or("");
            Ok(PathBuf::from(home).join(suffix))
        } else {
            Ok(self.to_path_buf())
        }
        .and_then(|path| path.canonicalize().or_else(|_| Ok(path)))
    }
}
