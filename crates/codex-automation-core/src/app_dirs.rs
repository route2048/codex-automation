use anyhow::{bail, Context, Result};
use serde_json::{json, Value};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct AppDirs {
    pub state_root: PathBuf,
    pub database: PathBuf,
    pub worktrees: PathBuf,
    pub logs: PathBuf,
    pub artifacts: PathBuf,
    pub backups: PathBuf,
}

impl AppDirs {
    pub fn as_json(&self) -> Value {
        json!({
            "state_root": display_path(&self.state_root),
            "database": display_path(&self.database),
            "worktrees": display_path(&self.worktrees),
            "logs": display_path(&self.logs),
            "artifacts": display_path(&self.artifacts),
            "backups": display_path(&self.backups),
        })
    }
}

fn path_json(path: &Path) -> Value {
    json!({
        "path": display_path(path),
        "exists": path.exists(),
    })
}

pub fn display_path(path: &Path) -> String {
    path.to_string_lossy().into_owned()
}

pub fn resolve_state_root() -> Result<PathBuf> {
    if let Some(raw) = env::var_os("CODEX_AUTOMATION_HOME") {
        if raw.is_empty() {
            bail!("CODEX_AUTOMATION_HOME is set but empty");
        }
        return Ok(PathBuf::from(raw));
    }
    #[cfg(target_os = "macos")]
    {
        let home = env::var_os("HOME").context("HOME is required on macOS")?;
        return Ok(PathBuf::from(home)
            .join("Library")
            .join("Application Support")
            .join("codex-automation"));
    }
    #[cfg(target_os = "windows")]
    {
        if let Some(local_app_data) = env::var_os("LOCALAPPDATA") {
            return Ok(PathBuf::from(local_app_data).join("codex-automation"));
        }
        let profile = env::var_os("USERPROFILE")
            .context("LOCALAPPDATA or USERPROFILE is required on Windows")?;
        return Ok(PathBuf::from(profile)
            .join("AppData")
            .join("Local")
            .join("codex-automation"));
    }
    #[cfg(all(not(target_os = "macos"), not(target_os = "windows")))]
    {
        if let Some(state_home) = env::var_os("XDG_STATE_HOME") {
            if state_home.is_empty() {
                bail!("XDG_STATE_HOME is set but empty");
            }
            return Ok(PathBuf::from(state_home).join("codex-automation"));
        }
        let home = env::var_os("HOME").context("HOME is required when XDG_STATE_HOME is unset")?;
        Ok(PathBuf::from(home)
            .join(".local")
            .join("state")
            .join("codex-automation"))
    }
}

pub fn app_dirs() -> Result<AppDirs> {
    let state_root = resolve_state_root()?;
    Ok(AppDirs {
        database: state_root.join("codex-automation.sqlite"),
        worktrees: state_root.join("worktrees"),
        logs: state_root.join("logs"),
        artifacts: state_root.join("artifacts"),
        backups: state_root.join("backups"),
        state_root,
    })
}

pub fn ensure_app_dirs() -> Result<AppDirs> {
    let dirs = app_dirs()?;
    std::fs::create_dir_all(&dirs.state_root)
        .with_context(|| format!("failed to create {}", display_path(&dirs.state_root)))?;
    std::fs::create_dir_all(&dirs.worktrees)
        .with_context(|| format!("failed to create {}", display_path(&dirs.worktrees)))?;
    std::fs::create_dir_all(&dirs.logs)
        .with_context(|| format!("failed to create {}", display_path(&dirs.logs)))?;
    std::fs::create_dir_all(&dirs.artifacts)
        .with_context(|| format!("failed to create {}", display_path(&dirs.artifacts)))?;
    std::fs::create_dir_all(&dirs.backups)
        .with_context(|| format!("failed to create {}", display_path(&dirs.backups)))?;
    Ok(dirs)
}

pub fn paths_summary(workspace: Option<&Path>) -> Result<Value> {
    let dirs = app_dirs()?;
    let env_home = env::var_os("CODEX_AUTOMATION_HOME").map(PathBuf::from);
    let workspace_payload = workspace.map(|path| {
        json!({
            "path": display_path(path),
            "exists": path.exists(),
            "config": path_json(&path.join("codex-automation.toml")),
            "targets": path_json(&path.join("targets")),
            "workers": path_json(&path.join("workers")),
            "reports": path_json(&path.join("reports")),
        })
    });
    Ok(json!({
        "status": "ok",
        "current_dir": display_path(&env::current_dir()?),
        "env": {
            "CODEX_AUTOMATION_HOME": env_home.as_ref().map(|path| display_path(path)),
            "CODEX_AUTOMATION_REPO": env::var_os("CODEX_AUTOMATION_REPO").map(|value| value.to_string_lossy().into_owned()),
            "CODEX_AUTOMATION_BIN": env::var_os("CODEX_AUTOMATION_BIN").map(|value| value.to_string_lossy().into_owned()),
        },
        "app_state": {
            "state_root": path_json(&dirs.state_root),
            "database": path_json(&dirs.database),
            "worktrees": path_json(&dirs.worktrees),
            "logs": path_json(&dirs.logs),
            "artifacts": path_json(&dirs.artifacts),
            "backups": path_json(&dirs.backups),
        },
        "control_workspace": workspace_payload,
    }))
}

fn delete_path(path: &Path) -> Result<bool> {
    if !path.exists() {
        return Ok(false);
    }
    let metadata = fs::symlink_metadata(path)
        .with_context(|| format!("failed to inspect {}", display_path(path)))?;
    if metadata.is_dir() {
        fs::remove_dir_all(path)
            .with_context(|| format!("failed to remove {}", display_path(path)))?;
    } else {
        fs::remove_file(path)
            .with_context(|| format!("failed to remove {}", display_path(path)))?;
    }
    Ok(true)
}

pub fn reset_state(
    workspace: Option<&Path>,
    include_workspace: bool,
    dry_run: bool,
    yes: bool,
    allow_default_home: bool,
) -> Result<Value> {
    if !dry_run && !yes {
        bail!("state reset is destructive; pass --dry-run to inspect or --yes to delete");
    }
    let env_home_is_set = env::var_os("CODEX_AUTOMATION_HOME").is_some();
    if !dry_run && !env_home_is_set && !allow_default_home {
        bail!("refusing to delete the default OS app state without CODEX_AUTOMATION_HOME; set CODEX_AUTOMATION_HOME for tests or pass --allow-default-home intentionally");
    }
    let dirs = app_dirs()?;
    let mut targets = vec![json!({
        "kind": "app_state",
        "path": display_path(&dirs.state_root),
        "exists": dirs.state_root.exists(),
        "action": if dry_run { "would_delete" } else { "delete" },
    })];
    if include_workspace {
        let workspace = workspace.context("--workspace is required with --include-workspace")?;
        let config_path = workspace.join("codex-automation.toml");
        if workspace.exists() && !config_path.is_file() {
            bail!(
                "refusing to delete workspace without codex-automation.toml: {}",
                display_path(workspace)
            );
        }
        targets.push(json!({
            "kind": "control_workspace",
            "path": display_path(workspace),
            "exists": workspace.exists(),
            "action": if dry_run { "would_delete" } else { "delete" },
        }));
    }
    let deleted = if dry_run {
        Vec::new()
    } else {
        let mut deleted = Vec::new();
        if delete_path(&dirs.state_root)? {
            deleted.push(display_path(&dirs.state_root));
        }
        if include_workspace {
            let workspace =
                workspace.context("--workspace is required with --include-workspace")?;
            if delete_path(workspace)? {
                deleted.push(display_path(workspace));
            }
        }
        deleted
    };
    Ok(json!({
        "status": if dry_run { "planned" } else { "reset" },
        "dry_run": dry_run,
        "env_home_required_for_delete": !allow_default_home,
        "targets": targets,
        "deleted": deleted,
    }))
}
