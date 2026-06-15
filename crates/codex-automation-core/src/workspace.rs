use crate::app_dirs::{display_path, ensure_app_dirs};
use crate::storage::{connect, now_iso, write_event};
use anyhow::{bail, Context, Result};
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeSet;
use std::env;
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
        "security-auditor.toml",
        include_str!("../templates/control-workspace/workers/security-auditor.toml"),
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

pub fn normalize_target_profile(profile: &str) -> Result<&'static str> {
    match profile.trim() {
        "observe" => Ok("observe"),
        "suggest" => Ok("suggest"),
        "balanced" => Ok("balanced"),
        "active" => Ok("active"),
        "aggressive" => {
            bail!("invalid target profile: aggressive; use active and explicit policy instead")
        }
        "release" => bail!(
            "invalid target profile: release; release work belongs in release-manager and release_policy"
        ),
        value => bail!(
            "invalid target profile: {value}; expected one of observe, suggest, balanced, active"
        ),
    }
}

fn autonomy_preset(profile: &str, key: &str) -> bool {
    match (profile, key) {
        (_, "can_create_workorders") => true,
        (_, "can_dispatch_workers") => true,
        ("observe", "can_propose_changes") => false,
        ("suggest" | "balanced" | "active", "can_propose_changes") => true,
        ("balanced" | "active", "can_edit_worktree") => true,
        (_, "can_edit_worktree") => false,
        ("balanced" | "active", "can_run_tests") => true,
        (_, "can_run_tests") => false,
        ("active", "can_refactor") => true,
        (_, "can_refactor") => false,
        (_, "can_change_dependencies") => false,
        ("balanced" | "active", "can_integrate") => true,
        (_, "can_integrate") => false,
        (_, "can_push") => false,
        (_, "can_deploy") => false,
        (_, "can_publish") => false,
        ("balanced" | "active", "can_edit_local_high_risk_paths") => true,
        (_, "can_edit_local_high_risk_paths") => false,
        _ => false,
    }
}

pub fn autonomy_policy(profile: &str) -> Result<Value> {
    let profile = normalize_target_profile(profile)?;
    Ok(json!({
        "profile": profile,
        "preset_source": "target_profile",
        "profile_is_preset_only": true,
        "can_create_workorders": autonomy_preset(profile, "can_create_workorders"),
        "can_dispatch_workers": autonomy_preset(profile, "can_dispatch_workers"),
        "can_propose_changes": autonomy_preset(profile, "can_propose_changes"),
        "can_edit_worktree": autonomy_preset(profile, "can_edit_worktree"),
        "can_run_tests": autonomy_preset(profile, "can_run_tests"),
        "can_refactor": autonomy_preset(profile, "can_refactor"),
        "can_change_dependencies": autonomy_preset(profile, "can_change_dependencies"),
        "can_integrate": autonomy_preset(profile, "can_integrate"),
        "can_push": autonomy_preset(profile, "can_push"),
        "can_deploy": autonomy_preset(profile, "can_deploy"),
        "can_publish": autonomy_preset(profile, "can_publish"),
        "can_edit_local_high_risk_paths": autonomy_preset(profile, "can_edit_local_high_risk_paths"),
        "max_dispatches_per_heartbeat": 8,
    }))
}

pub fn normalize_language_code(field: &str, value: &str) -> Result<String> {
    let normalized = value.trim().replace('_', "-").to_ascii_lowercase();
    if normalized.is_empty() {
        bail!("{field} language code is empty");
    }
    let valid = normalized
        .chars()
        .all(|ch| ch.is_ascii_lowercase() || ch.is_ascii_digit() || ch == '-')
        && normalized
            .split('-')
            .all(|part| !part.is_empty() && part.len() <= 16);
    if !valid {
        bail!("{field} language code must be a compact BCP-47-like tag such as en, ja, or ja-jp");
    }
    Ok(normalized)
}

pub fn language_policy(
    prompt_language: &str,
    final_response_language: &str,
    result_summary_language: &str,
) -> Result<Value> {
    Ok(json!({
        "prompt_language": normalize_language_code("prompt_language", prompt_language)?,
        "final_response_language": normalize_language_code("final_response_language", final_response_language)?,
        "result_summary_language": normalize_language_code("result_summary_language", result_summary_language)?,
        "purpose": "Keep operational prompts compact while controlling user-facing output language.",
    }))
}

fn language_policy_text(
    prompt_language: &str,
    final_response_language: &str,
    result_summary_language: &str,
) -> Result<String> {
    let policy = language_policy(
        prompt_language,
        final_response_language,
        result_summary_language,
    )?;
    Ok([
        "[language_policy]".to_owned(),
        "# prompt_language controls generated operational prompts. Final reports and result summaries can stay user-facing.".to_owned(),
        format!(
            "prompt_language = {}",
            toml_quote(
                policy
                    .get("prompt_language")
                    .and_then(Value::as_str)
                    .context("prompt language is missing")?
            )
        ),
        format!(
            "final_response_language = {}",
            toml_quote(
                policy
                    .get("final_response_language")
                    .and_then(Value::as_str)
                    .context("final response language is missing")?
            )
        ),
        format!(
            "result_summary_language = {}",
            toml_quote(
                policy
                    .get("result_summary_language")
                    .and_then(Value::as_str)
                    .context("result summary language is missing")?
            )
        ),
    ]
    .join("\n"))
}

fn autonomy_policy_text(profile: &str) -> Result<String> {
    let policy = autonomy_policy(profile)?;
    let bool_field = |key: &str| {
        policy
            .get(key)
            .and_then(Value::as_bool)
            .unwrap_or(false)
            .to_string()
    };
    let profile = policy
        .get("profile")
        .and_then(Value::as_str)
        .context("autonomy profile is missing")?;
    Ok([
        "[autonomy]".to_owned(),
        "# Generated from --profile. Edit explicit booleans here; do not rely on profile names as permissions.".to_owned(),
        format!("profile = {}", toml_quote(profile)),
        "preset_source = \"target_profile\"".to_owned(),
        "profile_is_preset_only = true".to_owned(),
        format!("can_create_workorders = {}", bool_field("can_create_workorders")),
        format!("can_dispatch_workers = {}", bool_field("can_dispatch_workers")),
        format!("can_propose_changes = {}", bool_field("can_propose_changes")),
        format!("can_edit_worktree = {}", bool_field("can_edit_worktree")),
        format!("can_run_tests = {}", bool_field("can_run_tests")),
        format!("can_refactor = {}", bool_field("can_refactor")),
        format!(
            "can_change_dependencies = {}",
            bool_field("can_change_dependencies")
        ),
        format!("can_integrate = {}", bool_field("can_integrate")),
        format!("can_push = {}", bool_field("can_push")),
        format!("can_deploy = {}", bool_field("can_deploy")),
        format!("can_publish = {}", bool_field("can_publish")),
        "# Local high-risk path edits are allowed for autonomous maintenance; external side effects stay approval-gated below.".to_owned(),
        format!(
            "can_edit_local_high_risk_paths = {}",
            bool_field("can_edit_local_high_risk_paths")
        ),
        "max_dispatches_per_heartbeat = 8".to_owned(),
    ]
    .join("\n"))
}

fn discovery_policy_text() -> String {
    [
        "[discovery]".to_owned(),
        "# Runtime discovery reads targets/<id>.scopes.toml first; shards are the fallback.".to_owned(),
        "# Read-only discovery workorders may run in parallel against the shared target worktree.".to_owned(),
        "allow_parallel_read_only = true".to_owned(),
        "max_parallel_workorders = 8".to_owned(),
        "max_new_workorders_per_heartbeat = 8".to_owned(),
        "# Keep repeated heartbeats cheap: quiet scopes at the current HEAD are skipped until the target HEAD changes.".to_owned(),
        "rescan_quiet_same_head = false".to_owned(),
        "shards = [\"repository-map\", \"source-code\", \"tests-and-quality\", \"build-and-dependencies\", \"docs-and-onboarding\", \"ops-and-runtime\"]".to_owned(),
    ]
    .join("\n")
}

fn security_policy_text() -> String {
    let sensitive_terms = [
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
    ];
    let sensitive_path_patterns = [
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
    ];
    [
        "[security]".to_owned(),
        "# When enabled, security-sensitive discovery findings are reviewed by security-auditor before fix workorders are created.".to_owned(),
        "mode = \"auto\"".to_owned(),
        "auto_threat_model = true".to_owned(),
        "threat_model_on_surface_change = true".to_owned(),
        "threat_model_min_surface_count = 1".to_owned(),
        "scan_on_high_risk_findings = true".to_owned(),
        "require_security_review_before_fix = true".to_owned(),
        "plugin_preferred = true".to_owned(),
        "fallback_local_review = true".to_owned(),
        "report_root = \"reports/security\"".to_owned(),
        "# Seed hints only; security surfaces are generated from scope metadata, trust boundaries, data, and side effects.".to_owned(),
        format!("sensitive_terms = {}", toml_string_array(&sensitive_terms)),
        format!(
            "sensitive_path_patterns = {}",
            toml_string_array(&sensitive_path_patterns)
        ),
    ]
    .join("\n")
}

#[derive(Clone, Debug)]
struct GeneratedScope {
    id: String,
    title: String,
    kind: String,
    paths: Vec<String>,
    tests: Vec<String>,
    risk: String,
    thread_reuse: String,
    scan_policy: String,
    enabled: bool,
}

impl GeneratedScope {
    fn discovery(id: &str, title: &str, paths: &[&str], tests: &[&str], risk: &str) -> Self {
        Self {
            id: id.to_owned(),
            title: title.to_owned(),
            kind: "repo_discovery".to_owned(),
            paths: paths.iter().map(|value| (*value).to_owned()).collect(),
            tests: tests.iter().map(|value| (*value).to_owned()).collect(),
            risk: risk.to_owned(),
            thread_reuse: "per_scope".to_owned(),
            scan_policy: "diff_or_periodic".to_owned(),
            enabled: true,
        }
    }
}

fn target_scopes_path(workspace: &Path, target_id: &str) -> PathBuf {
    workspace
        .join("targets")
        .join(format!("{target_id}.scopes.toml"))
}

fn path_exists(repo: &Path, rel: &str) -> bool {
    repo.join(rel).exists()
}

fn existing_paths(repo: &Path, candidates: &[&str]) -> Vec<String> {
    candidates
        .iter()
        .filter(|candidate| path_exists(repo, candidate))
        .map(|candidate| (*candidate).to_owned())
        .collect()
}

fn glob_children(paths: &[String]) -> Vec<String> {
    paths.iter().map(|path| format!("{path}/**")).collect()
}

fn push_scope(
    scopes: &mut Vec<GeneratedScope>,
    seen: &mut BTreeSet<String>,
    scope: GeneratedScope,
) {
    if seen.insert(scope.id.clone()) {
        scopes.push(scope);
    }
}

fn generate_target_scopes(repo: &Path) -> Vec<GeneratedScope> {
    let mut scopes = Vec::new();
    let mut seen = BTreeSet::new();
    push_scope(
        &mut scopes,
        &mut seen,
        GeneratedScope::discovery(
            "repository-map",
            "Map repository structure and automation opportunities",
            &["**"],
            &[],
            "low",
        ),
    );

    let route2048_like = path_exists(repo, "client")
        || path_exists(repo, "container/main")
        || path_exists(repo, "container/payments")
        || path_exists(repo, "container/session-orchestrator")
        || path_exists(repo, "deploy/envs");
    if route2048_like {
        if path_exists(repo, "client") {
            push_scope(
                &mut scopes,
                &mut seen,
                GeneratedScope::discovery(
                    "source:client-app",
                    "Inspect client app, shared UI, public pages, and native shell",
                    &[
                        "client/src/**",
                        "client/src-tauri/**",
                        "client/package.json",
                        "client/next.config.*",
                    ],
                    &["client/src/**/*.test.*", "client/src/**/*.spec.*"],
                    "medium",
                ),
            );
        }
        if path_exists(repo, "container/main") {
            push_scope(
                &mut scopes,
                &mut seen,
                GeneratedScope::discovery(
                    "source:main-api",
                    "Inspect main API service and shared API helpers",
                    &["container/main/**", "container/shared/**"],
                    &["container/main/**/tests/**", "container/main/**/*test*.py"],
                    "medium",
                ),
            );
        }
        if path_exists(repo, "container/main/api/v1/app/src/artifacts")
            || path_exists(repo, "container/main/api/v1/app/src/chat")
        {
            push_scope(
                &mut scopes,
                &mut seen,
                GeneratedScope::discovery(
                    "source:main-runtime-flows",
                    "Inspect main API artifact, chat, worker, and runtime-facing flows",
                    &[
                        "container/main/api/v1/app/src/artifacts/**",
                        "container/main/api/v1/app/src/chat/**",
                        "container/main/api/v1/app/src/workers/**",
                        "container/main/api/v1/app/src/mcp/**",
                    ],
                    &["container/main/**/tests/**"],
                    "medium",
                ),
            );
        }
        if path_exists(repo, "container/payments") {
            push_scope(
                &mut scopes,
                &mut seen,
                GeneratedScope::discovery(
                    "source:payments",
                    "Inspect payments service boundaries without changing billing behavior",
                    &["container/payments/**"],
                    &[
                        "container/payments/**/tests/**",
                        "container/payments/**/*test*.py",
                    ],
                    "high",
                ),
            );
        }
        if path_exists(repo, "container/session-orchestrator") {
            push_scope(
                &mut scopes,
                &mut seen,
                GeneratedScope::discovery(
                    "source:session-orchestrator",
                    "Inspect session orchestration service and runtime launch contract",
                    &["container/session-orchestrator/**"],
                    &["container/session-orchestrator/**/tests/**"],
                    "medium",
                ),
            );
        }
        if path_exists(repo, "container/session-runtime") {
            push_scope(
                &mut scopes,
                &mut seen,
                GeneratedScope::discovery(
                    "source:session-runtime",
                    "Inspect session runtime image and in-session API behavior",
                    &["container/session-runtime/**"],
                    &["container/session-runtime/**/tests/**"],
                    "medium",
                ),
            );
        }
        if path_exists(repo, "deploy") {
            push_scope(
                &mut scopes,
                &mut seen,
                GeneratedScope::discovery(
                    "ops:deploy-manifests",
                    "Inspect deploy manifests, operator docs, and environment contracts",
                    &["deploy/**", ".github/workflows/**"],
                    &["deploy/**/*.test.*"],
                    "high",
                ),
            );
        }
        if path_exists(repo, "tests/coverage-map.yaml") || path_exists(repo, "tests") {
            push_scope(
                &mut scopes,
                &mut seen,
                GeneratedScope::discovery(
                    "tests:coverage-gate",
                    "Inspect coverage gate, test mapping, and changed-path validation",
                    &["tests/**", "scripts/**"],
                    &["tests/**"],
                    "medium",
                ),
            );
        }
    }

    let entrypoint_roots = existing_paths(
        repo,
        &[
            "api",
            "app/api",
            "pages/api",
            "src/api",
            "src/routes",
            "server/routes",
            "routes",
            "functions",
            "lambda",
        ],
    );
    if !entrypoint_roots.is_empty() {
        let entrypoint_globs = glob_children(&entrypoint_roots);
        let entrypoint_refs: Vec<&str> = entrypoint_globs.iter().map(String::as_str).collect();
        push_scope(
            &mut scopes,
            &mut seen,
            GeneratedScope::discovery(
                "source:entrypoints",
                "Inspect external entrypoints, request routing, and boundary validation",
                &entrypoint_refs,
                &["tests/**", "test/**", "**/*test*", "**/*spec*"],
                "high",
            ),
        );
    }

    push_scope(
        &mut scopes,
        &mut seen,
        GeneratedScope::discovery(
            "source-code",
            "Inspect general source code outside more specific scopes",
            &[
                "src/**",
                "lib/**",
                "crates/**",
                "packages/**",
                "apps/**",
                "services/**",
            ],
            &["tests/**", "**/*test*", "**/*spec*"],
            "medium",
        ),
    );
    push_scope(
        &mut scopes,
        &mut seen,
        GeneratedScope::discovery(
            "tests-and-quality",
            "Inspect tests, quality gates, CI, and static analysis",
            &[
                "tests/**",
                "test/**",
                "spec/**",
                ".github/workflows/**",
                "coverage/**",
            ],
            &["tests/**", "test/**", "spec/**"],
            "medium",
        ),
    );
    push_scope(
        &mut scopes,
        &mut seen,
        GeneratedScope::discovery(
            "build-and-dependencies",
            "Inspect build manifests, dependency declarations, and release packaging",
            &[
                "Cargo.toml",
                "Cargo.lock",
                "package.json",
                "pnpm-lock.yaml",
                "pnpm-workspace.yaml",
                "pyproject.toml",
                "requirements*.txt",
                "Makefile",
            ],
            &[],
            "medium",
        ),
    );
    push_scope(
        &mut scopes,
        &mut seen,
        GeneratedScope::discovery(
            "docs-and-onboarding",
            "Inspect documentation, setup paths, and agent instructions",
            &["README*", "docs/**", "AGENTS.md", ".codex/**", "skills/**"],
            &[],
            "low",
        ),
    );
    push_scope(
        &mut scopes,
        &mut seen,
        GeneratedScope::discovery(
            "ops-and-runtime",
            "Inspect runtime operations, scripts, containers, and local tooling",
            &[
                "deploy/**",
                "ops/**",
                "scripts/**",
                "Dockerfile",
                "docker-compose*.yml",
                ".github/**",
            ],
            &[],
            "medium",
        ),
    );
    scopes
}

fn toml_vec_string_array(values: &[String]) -> String {
    let quoted: Vec<String> = values.iter().map(|value| toml_quote(value)).collect();
    format!("[{}]", quoted.join(", "))
}

#[derive(Default)]
struct SecuritySurfaceProfile {
    relevant: bool,
    signals: Vec<String>,
    trust_boundaries: Vec<String>,
    data_classes: Vec<String>,
    external_entrypoints: Vec<String>,
    external_side_effects: Vec<String>,
}

fn text_has_any(text: &str, terms: &[&str]) -> bool {
    terms.iter().any(|term| text.contains(term))
}

fn security_surface_profile(scope: &GeneratedScope) -> SecuritySurfaceProfile {
    let mut profile = SecuritySurfaceProfile::default();
    let mut text_parts = vec![scope.id.as_str(), scope.title.as_str(), scope.risk.as_str()];
    text_parts.extend(scope.paths.iter().map(String::as_str));
    let text = text_parts.join("\n").to_ascii_lowercase();

    if scope.risk.eq_ignore_ascii_case("high") {
        profile.relevant = true;
        push_unique(&mut profile.signals, "high_risk_scope");
    }
    if text_has_any(
        &text,
        &[
            "api",
            "route",
            "router",
            "controller",
            "endpoint",
            "webhook",
            "graphql",
            "http",
            "mcp",
        ],
    ) {
        profile.relevant = true;
        push_unique(&mut profile.signals, "external_entrypoint");
        push_unique(
            &mut profile.trust_boundaries,
            "untrusted input crosses into application code",
        );
        for path in &scope.paths {
            if text_has_any(
                &path.to_ascii_lowercase(),
                &["api", "route", "controller", "webhook", "graphql", "mcp"],
            ) {
                push_unique(&mut profile.external_entrypoints, path);
            }
        }
    }
    if text_has_any(
        &text,
        &[
            "auth",
            "admin",
            "permission",
            "role",
            "claim",
            "access",
            "session",
            "token",
        ],
    ) {
        profile.relevant = true;
        push_unique(&mut profile.signals, "identity_or_authorization_boundary");
        push_unique(
            &mut profile.trust_boundaries,
            "principal identity or privilege level changes",
        );
        push_unique(
            &mut profile.data_classes,
            "identity/session/authorization data",
        );
    }
    if text_has_any(
        &text,
        &["secret", "credential", ".env", "key", "cookie", "jwt"],
    ) {
        profile.relevant = true;
        push_unique(&mut profile.signals, "secret_or_session_material");
        push_unique(&mut profile.data_classes, "secret or credential material");
    }
    if text_has_any(
        &text,
        &[
            "payment",
            "billing",
            "stripe",
            "invoice",
            "subscription",
            "checkout",
        ],
    ) {
        profile.relevant = true;
        push_unique(&mut profile.signals, "financial_or_provider_boundary");
        push_unique(
            &mut profile.data_classes,
            "billing/customer/payment metadata",
        );
        push_unique(
            &mut profile.external_side_effects,
            "payment provider mutation",
        );
    }
    if text_has_any(
        &text,
        &[
            "deploy",
            ".github/workflows",
            "terraform",
            "cloud",
            "aws",
            "gcp",
            "azure",
            "fly",
            "k8s",
            "kubernetes",
            "docker",
        ],
    ) {
        profile.relevant = true;
        push_unique(&mut profile.signals, "delivery_or_infrastructure_boundary");
        push_unique(
            &mut profile.trust_boundaries,
            "source changes can mutate runtime or provider state",
        );
        push_unique(
            &mut profile.external_side_effects,
            "deployment/provider mutation",
        );
    }
    if text_has_any(
        &text,
        &[
            "runtime", "sandbox", "worker", "exec", "process", "agent", "tool",
        ],
    ) {
        profile.relevant = true;
        push_unique(&mut profile.signals, "code_execution_or_tool_boundary");
        push_unique(
            &mut profile.trust_boundaries,
            "generated or user-controlled work crosses an execution boundary",
        );
        push_unique(
            &mut profile.external_side_effects,
            "tool or process execution",
        );
    }
    if text_has_any(
        &text,
        &[
            "upload", "file", "blob", "object", "storage", "s3", "artifact",
        ],
    ) {
        profile.relevant = true;
        push_unique(&mut profile.signals, "file_or_object_storage_boundary");
        push_unique(
            &mut profile.data_classes,
            "user-controlled files or artifacts",
        );
    }
    if text_has_any(
        &text,
        &[
            "database",
            "db",
            "migration",
            "sql",
            "postgres",
            "redis",
            "cache",
        ],
    ) {
        profile.relevant = true;
        push_unique(&mut profile.signals, "data_store_boundary");
        push_unique(&mut profile.data_classes, "persistent application data");
    }
    profile
}

fn target_scopes_text(target_id: &str, repo_path: &Path, generated_at: &str) -> String {
    let mut lines = vec![
        "version = 1".to_owned(),
        format!("target_id = {}", toml_quote(target_id)),
        format!("generated_at = {}", toml_quote(generated_at)),
        "mode = \"auto_generated_editable\"".to_owned(),
        format!("repo_path = {}", toml_quote(&display_path(repo_path))),
        String::new(),
        "# Edit this file to add, disable, rename, or narrow discovery scopes.".to_owned(),
        "# Each enabled scope gets stable per-scope worker thread reuse.".to_owned(),
        "# Security fields are generated hints, not fixed categories; edit them to match target-specific trust boundaries.".to_owned(),
    ];
    for scope in generate_target_scopes(repo_path) {
        let security = security_surface_profile(&scope);
        lines.push(String::new());
        lines.push("[[scopes]]".to_owned());
        lines.push(format!("id = {}", toml_quote(&scope.id)));
        lines.push(format!("title = {}", toml_quote(&scope.title)));
        lines.push(format!("kind = {}", toml_quote(&scope.kind)));
        lines.push(format!("paths = {}", toml_vec_string_array(&scope.paths)));
        lines.push(format!("tests = {}", toml_vec_string_array(&scope.tests)));
        lines.push(format!("risk = {}", toml_quote(&scope.risk)));
        lines.push(format!(
            "thread_reuse = {}",
            toml_quote(&scope.thread_reuse)
        ));
        lines.push(format!("scan_policy = {}", toml_quote(&scope.scan_policy)));
        lines.push(format!("enabled = {}", scope.enabled));
        lines.push(format!("security_relevant = {}", security.relevant));
        lines.push(format!(
            "security_signals = {}",
            toml_vec_string_array(&security.signals)
        ));
        lines.push(format!(
            "trust_boundaries = {}",
            toml_vec_string_array(&security.trust_boundaries)
        ));
        lines.push(format!(
            "data_classes = {}",
            toml_vec_string_array(&security.data_classes)
        ));
        lines.push(format!(
            "external_entrypoints = {}",
            toml_vec_string_array(&security.external_entrypoints)
        ));
        lines.push(format!(
            "external_side_effects = {}",
            toml_vec_string_array(&security.external_side_effects)
        ));
    }
    lines.join("\n")
}

pub fn ensure_target_scope_registry(conn: &Connection, target_id: &str) -> Result<Value> {
    let (repo_path, workspace_path): (String, String) = conn
        .query_row(
            "SELECT targets.repo_path, workspaces.path
             FROM targets
             JOIN workspaces ON workspaces.id = targets.workspace_id
             WHERE targets.id = ?1",
            params![target_id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .optional()?
        .with_context(|| format!("target is not registered: {target_id}"))?;
    let repo = PathBuf::from(repo_path);
    let scope_registry_path = target_scopes_path(Path::new(&workspace_path), target_id);
    if scope_registry_path.exists() {
        return Ok(json!({
            "status": "present",
            "target_id": target_id,
            "path": display_path(&scope_registry_path),
        }));
    }
    let now = now_iso();
    fs::create_dir_all(
        scope_registry_path
            .parent()
            .context("target scopes path has no parent")?,
    )?;
    fs::write(
        &scope_registry_path,
        target_scopes_text(target_id, &repo, &now),
    )
    .with_context(|| {
        format!(
            "failed to write target scope registry {}",
            display_path(&scope_registry_path)
        )
    })?;
    write_event(
        conn,
        "target_scope_registry_created",
        Some(target_id),
        None,
        &json!({"path": display_path(&scope_registry_path)}),
    )?;
    Ok(json!({
        "status": "created",
        "target_id": target_id,
        "path": display_path(&scope_registry_path),
    }))
}

fn approval_policy_text() -> String {
    [
        "[approval_policy]".to_owned(),
        "# High-risk path names are context labels, not a blanket local-edit ban.".to_owned(),
        "requires_user_for_high_risk_external_side_effects = true".to_owned(),
        "requires_user_for_dependency_changes = true".to_owned(),
        "requires_user_for_auth_payments_security = true".to_owned(),
        "requires_user_for_db_schema_changes = true".to_owned(),
        "requires_user_for_destructive_commands = true".to_owned(),
        "requires_user_for_network_provider_state = true".to_owned(),
        "requires_user_for_deploy_push_publish = true".to_owned(),
        String::new(),
        "[release_policy]".to_owned(),
        "# Release work is domain policy, not a target autonomy profile.".to_owned(),
        "enabled = false".to_owned(),
        "requires_user_confirmation = true".to_owned(),
        "push_policy = \"never\"".to_owned(),
        "deploy_policy = \"never\"".to_owned(),
        "publish_policy = \"never\"".to_owned(),
    ]
    .join("\n")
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

fn resolve_codex_home() -> Result<PathBuf> {
    if let Some(raw) = env::var_os("CODEX_HOME") {
        if raw.is_empty() {
            bail!("CODEX_HOME is set but empty");
        }
        return Ok(PathBuf::from(raw));
    }
    if let Some(home) = env::var_os("HOME") {
        return Ok(PathBuf::from(home).join(".codex"));
    }
    if let Some(profile) = env::var_os("USERPROFILE") {
        return Ok(PathBuf::from(profile).join(".codex"));
    }
    bail!("CODEX_HOME, HOME, or USERPROFILE is required to resolve Codex automations")
}

fn normalize_status(value: &str) -> String {
    value.trim().to_ascii_uppercase()
}

fn automation_file_path(automation_id: &str) -> Result<PathBuf> {
    Ok(resolve_codex_home()?
        .join("automations")
        .join(automation_id)
        .join("automation.toml"))
}

fn automations_root() -> Result<PathBuf> {
    Ok(resolve_codex_home()?.join("automations"))
}

fn automation_file_status(automation_id: &str) -> Value {
    let path = match automation_file_path(automation_id) {
        Ok(path) => path,
        Err(error) => {
            return json!({
                "status": "unavailable",
                "exists": false,
                "reason": error.to_string(),
            })
        }
    };
    if !path.exists() {
        return json!({
            "status": "missing",
            "exists": false,
            "path": display_path(&path),
        });
    }
    let text = match fs::read_to_string(&path) {
        Ok(text) => text,
        Err(error) => {
            return json!({
                "status": "unreadable",
                "exists": true,
                "path": display_path(&path),
                "reason": error.to_string(),
            })
        }
    };
    let parsed = match text.parse::<toml::Value>() {
        Ok(parsed) => parsed,
        Err(error) => {
            return json!({
                "status": "invalid",
                "exists": true,
                "path": display_path(&path),
                "reason": error.to_string(),
            })
        }
    };
    json!({
        "status": parsed.get("status").and_then(toml::Value::as_str),
        "exists": true,
        "path": display_path(&path),
        "id": parsed.get("id").and_then(toml::Value::as_str),
        "kind": parsed.get("kind").and_then(toml::Value::as_str),
        "name": parsed.get("name").and_then(toml::Value::as_str),
        "target_thread_id": parsed.get("target_thread_id").and_then(toml::Value::as_str),
        "rrule": parsed.get("rrule").and_then(toml::Value::as_str),
        "updated_at": parsed.get("updated_at").and_then(toml::Value::as_integer),
    })
}

fn supervisor_target_json(entry: &SupervisorTargetState) -> Value {
    let automation_file = automation_file_status(&entry.heartbeat_automation_id);
    let automation_exists = automation_file
        .get("exists")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let automation_status = automation_exists
        .then(|| automation_file.get("status").and_then(Value::as_str))
        .flatten();
    let automation_thread_id = automation_exists
        .then(|| {
            automation_file
                .get("target_thread_id")
                .and_then(Value::as_str)
        })
        .flatten();
    let recorded_status_stale = automation_status
        .map(|status| normalize_status(status) != normalize_status(&entry.status))
        .unwrap_or(false);
    let target_thread_mismatch = automation_thread_id
        .map(|thread_id| thread_id != entry.control_plane_thread_id)
        .unwrap_or(false);
    let status_source = if automation_status.is_some() {
        "automation_file"
    } else {
        "recorded_state"
    };
    json!({
        "target_id": entry.target_id,
        "control_plane_thread_id": entry.control_plane_thread_id,
        "heartbeat_automation_id": entry.heartbeat_automation_id,
        "generation": entry.generation,
        "status": automation_status.unwrap_or(&entry.status),
        "status_source": status_source,
        "recorded_status": entry.status,
        "recorded_status_stale": recorded_status_stale,
        "status_mismatch": false,
        "target_thread_mismatch": target_thread_mismatch,
        "automation_file": automation_file,
        "source": entry.source,
        "installed_at": entry.installed_at,
        "updated_at": entry.updated_at,
        "retired_thread_ids": entry.retired_thread_ids,
        "retired_automation_ids": entry.retired_automation_ids,
    })
}

pub fn supervisor_automations(workspace: &Path, target_id: Option<&str>) -> Result<Value> {
    let workspace = workspace.expand_home()?;
    let workspace_id = workspace_id_from_config(&workspace)?;
    let workspace_text = display_path(&workspace);
    let state = read_supervisor_state(&workspace)?;
    let root = automations_root()?;
    let installed = target_id.and_then(|requested| {
        state
            .targets
            .iter()
            .find(|entry| entry.target_id == requested)
    });
    let mut automations = Vec::new();
    if root.is_dir() {
        for entry in fs::read_dir(&root).with_context(|| {
            format!(
                "failed to read automations directory {}",
                display_path(&root)
            )
        })? {
            let entry = entry?;
            let path = entry.path().join("automation.toml");
            if !path.is_file() {
                continue;
            }
            let text = fs::read_to_string(&path)
                .with_context(|| format!("failed to read {}", display_path(&path)))?;
            let parsed: toml::Value = match text.parse() {
                Ok(parsed) => parsed,
                Err(error) => {
                    automations.push(json!({
                        "status": "invalid",
                        "path": display_path(&path),
                        "reason": error.to_string(),
                    }));
                    continue;
                }
            };
            let id = parsed
                .get("id")
                .and_then(toml::Value::as_str)
                .unwrap_or_default();
            let name = parsed
                .get("name")
                .and_then(toml::Value::as_str)
                .unwrap_or_default();
            let prompt = parsed
                .get("prompt")
                .and_then(toml::Value::as_str)
                .unwrap_or_default();
            let status = parsed
                .get("status")
                .and_then(toml::Value::as_str)
                .unwrap_or_default();
            let target_thread_id = parsed
                .get("target_thread_id")
                .and_then(toml::Value::as_str)
                .unwrap_or_default();
            let codex_automation_match = id.contains("codex-automation")
                || name.contains("codex-automation")
                || prompt.contains("codex-automation");
            let target_match = target_id
                .map(|requested| {
                    id.contains(requested) || name.contains(requested) || prompt.contains(requested)
                })
                .unwrap_or(true);
            let workspace_match = prompt.contains(&workspace_text);
            let recorded_match = installed
                .map(|entry| entry.heartbeat_automation_id == id)
                .unwrap_or(false);
            if !recorded_match && !(codex_automation_match && (target_match || workspace_match)) {
                continue;
            }
            let relationship = if let Some(entry) = installed {
                if entry.heartbeat_automation_id == id
                    && entry.control_plane_thread_id == target_thread_id
                {
                    "current"
                } else if entry.heartbeat_automation_id == id {
                    "recorded_mismatch"
                } else {
                    "stale_matching"
                }
            } else {
                "matching"
            };
            automations.push(json!({
                "id": id,
                "kind": parsed.get("kind").and_then(toml::Value::as_str),
                "name": name,
                "status": status,
                "normalized_status": normalize_status(status),
                "target_thread_id": target_thread_id,
                "rrule": parsed.get("rrule").and_then(toml::Value::as_str),
                "updated_at": parsed.get("updated_at").and_then(toml::Value::as_integer),
                "path": display_path(&path),
                "relationship": relationship,
                "matches": {
                    "codex_automation": codex_automation_match,
                    "target_id": target_match,
                    "control_workspace": workspace_match,
                    "recorded_supervisor": recorded_match,
                },
            }));
        }
    }
    automations.sort_by(|left, right| {
        left.get("relationship")
            .and_then(Value::as_str)
            .unwrap_or("")
            .cmp(
                right
                    .get("relationship")
                    .and_then(Value::as_str)
                    .unwrap_or(""),
            )
            .then(
                left.get("id")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .cmp(right.get("id").and_then(Value::as_str).unwrap_or("")),
            )
    });
    let matching_count = automations.len();
    let stale_count = automations
        .iter()
        .filter(|item| item.get("relationship").and_then(Value::as_str) == Some("stale_matching"))
        .count();
    let paused_matching_count = automations
        .iter()
        .filter(|item| item.get("normalized_status").and_then(Value::as_str) == Some("PAUSED"))
        .count();
    Ok(json!({
        "status": "ok",
        "workspace_id": workspace_id,
        "workspace": workspace_text,
        "target_id": target_id,
        "automations_root": display_path(&root),
        "matching_count": matching_count,
        "stale_count": stale_count,
        "paused_matching_count": paused_matching_count,
        "recommended_heartbeat_status": if paused_matching_count > 0 { "PAUSED" } else { "ACTIVE" },
        "recommendation_reason": if paused_matching_count > 0 {
            "matching_paused_automation_exists"
        } else {
            "fresh_or_active_setup"
        },
        "automations": automations,
    }))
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
        "alembic",
        "alembic/versions",
        "database",
        "db",
        "schema.sql",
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

pub fn integration_policy_discovery(repo_path: &Path, profile: &str) -> Value {
    let profile = normalize_target_profile(profile).unwrap_or("balanced");
    let autonomous_integration = matches!(profile, "balanced" | "active");
    let current_branch = run_git(repo_path, &["branch", "--show-current"]).unwrap_or_default();
    let origin_head = remote_default_branch(repo_path);
    let upstream = remote_tracking_branch(repo_path);
    let head = run_git(repo_path, &["rev-parse", "HEAD"]).ok();
    let status_text =
        run_git(repo_path, &["status", "--porcelain=v1"]).unwrap_or_else(|_| String::new());
    let dirty = !status_text.trim().is_empty();
    let dirty_requires_user_confirmation = false;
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
            "dirty": dirty,
        },
        "policy": {
            "auto_merge": autonomous_integration,
            "auto_commit": true,
            "mode": "fast_forward_only",
            "canonical_branch": canonical_branch,
            "canonical_branch_source": canonical_branch_source,
            "canonical_dirty_policy": if autonomous_integration { "checkpoint" } else { "block" },
            "canonical_auto_commit": autonomous_integration,
            "canonical_checkpoint_include_untracked": true,
            "worker_base": "canonical_head",
            "worktree_sync": if autonomous_integration { "rebase_onto_canonical" } else { "none" },
            "post_integrate_worktree_sync": autonomous_integration,
            "push_policy": "never",
            "requires_user_confirmation": !autonomous_integration,
            "dirty_requires_user_confirmation": dirty_requires_user_confirmation,
            "canonical_checkpoint_mode": "classify_and_commit",
            "canonical_checkpoint_unknown_policy": "commit_misc",
            "canonical_checkpoint_high_risk_policy": "commit_separately",
            "canonical_checkpoint_secret_policy": "needs_user",
            "canonical_checkpoint_large_file_policy": "needs_user",
            "canonical_checkpoint_max_file_bytes": 10_485_760,
            "canonical_checkpoint_max_files_per_commit": 50,
            "required_tests": [],
            "high_risk_path_patterns": high_risk_path_patterns(),
        },
        "questions": integration_questions(),
    })
}

fn integration_policy_text(repo_path: &Path, profile: &str) -> String {
    let discovery = integration_policy_discovery(repo_path, profile);
    let policy = discovery.get("policy").unwrap_or(&Value::Null);
    let git = discovery.get("git").unwrap_or(&Value::Null);
    let auto_merge = policy
        .get("auto_merge")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let canonical_dirty_policy = policy
        .get("canonical_dirty_policy")
        .and_then(Value::as_str)
        .unwrap_or("block");
    let canonical_auto_commit = policy
        .get("canonical_auto_commit")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let canonical_checkpoint_include_untracked = policy
        .get("canonical_checkpoint_include_untracked")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    let worktree_sync = policy
        .get("worktree_sync")
        .and_then(Value::as_str)
        .unwrap_or("none");
    let post_integrate_worktree_sync = policy
        .get("post_integrate_worktree_sync")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let requires_user_confirmation = policy
        .get("requires_user_confirmation")
        .and_then(Value::as_bool)
        .unwrap_or(true);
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
    let dirty_requires_user_confirmation = policy
        .get("dirty_requires_user_confirmation")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let canonical_checkpoint_mode = policy
        .get("canonical_checkpoint_mode")
        .and_then(Value::as_str)
        .unwrap_or("classify_and_commit");
    let canonical_checkpoint_unknown_policy = policy
        .get("canonical_checkpoint_unknown_policy")
        .and_then(Value::as_str)
        .unwrap_or("commit_misc");
    let canonical_checkpoint_high_risk_policy = policy
        .get("canonical_checkpoint_high_risk_policy")
        .and_then(Value::as_str)
        .unwrap_or("commit_separately");
    let canonical_checkpoint_secret_policy = policy
        .get("canonical_checkpoint_secret_policy")
        .and_then(Value::as_str)
        .unwrap_or("needs_user");
    let canonical_checkpoint_large_file_policy = policy
        .get("canonical_checkpoint_large_file_policy")
        .and_then(Value::as_str)
        .unwrap_or("needs_user");
    let canonical_checkpoint_max_file_bytes = policy
        .get("canonical_checkpoint_max_file_bytes")
        .and_then(Value::as_i64)
        .unwrap_or(10_485_760);
    let canonical_checkpoint_max_files_per_commit = policy
        .get("canonical_checkpoint_max_files_per_commit")
        .and_then(Value::as_i64)
        .unwrap_or(50);
    [
        "[integration_policy]".to_owned(),
        "# Generated during target setup. Balanced/active profiles enable local autonomous integration. Local commits are reversible; push, deploy, publish, and provider changes remain separately gated."
            .to_owned(),
        format!("auto_merge = {auto_merge}"),
        "auto_commit = true".to_owned(),
        "mode = \"fast_forward_only\"".to_owned(),
        format!("canonical_branch = {}", toml_quote(canonical_branch)),
        format!(
            "canonical_branch_source = {}",
                toml_quote(canonical_branch_source)
        ),
        format!(
            "canonical_dirty_policy = {}",
            toml_quote(canonical_dirty_policy)
        ),
        format!("canonical_auto_commit = {canonical_auto_commit}"),
        format!(
            "canonical_checkpoint_include_untracked = {canonical_checkpoint_include_untracked}"
        ),
        "worker_base = \"canonical_head\"".to_owned(),
        format!("worktree_sync = {}", toml_quote(worktree_sync)),
        format!("post_integrate_worktree_sync = {post_integrate_worktree_sync}"),
        "push_policy = \"never\"".to_owned(),
        format!("requires_user_confirmation = {requires_user_confirmation}"),
        format!("dirty_requires_user_confirmation = {dirty_requires_user_confirmation}"),
        format!(
            "canonical_checkpoint_mode = {}",
            toml_quote(canonical_checkpoint_mode)
        ),
        format!(
            "canonical_checkpoint_unknown_policy = {}",
            toml_quote(canonical_checkpoint_unknown_policy)
        ),
        format!(
            "canonical_checkpoint_high_risk_policy = {}",
            toml_quote(canonical_checkpoint_high_risk_policy)
        ),
        format!(
            "canonical_checkpoint_secret_policy = {}",
            toml_quote(canonical_checkpoint_secret_policy)
        ),
        format!(
            "canonical_checkpoint_large_file_policy = {}",
            toml_quote(canonical_checkpoint_large_file_policy)
        ),
        format!("canonical_checkpoint_max_file_bytes = {canonical_checkpoint_max_file_bytes}"),
        format!("canonical_checkpoint_max_files_per_commit = {canonical_checkpoint_max_files_per_commit}"),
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
        .map(supervisor_target_json)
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

pub fn sync_supervisor_status(workspace: &Path, target_id: &str) -> Result<Value> {
    validate_target_id(target_id)?;
    let workspace = workspace.expand_home()?;
    let workspace_id = workspace_id_from_config(&workspace)?;
    let mut state = read_supervisor_state(&workspace)?;
    let now = now_iso();
    let Some(entry) = state
        .targets
        .iter_mut()
        .find(|entry| entry.target_id == target_id)
    else {
        bail!("supervisor target is not installed: {target_id}");
    };
    let automation_file = automation_file_status(&entry.heartbeat_automation_id);
    if !automation_file
        .get("exists")
        .and_then(Value::as_bool)
        .unwrap_or(false)
    {
        return Ok(json!({
            "status": "blocked",
            "reason": "heartbeat_automation_file_missing",
            "workspace_id": workspace_id,
            "target_id": target_id,
            "automation_file": automation_file,
            "supervisor": supervisor_status(&workspace, Some(target_id))?,
        }));
    }
    let Some(actual_status) = automation_file
        .get("status")
        .and_then(Value::as_str)
        .map(str::to_owned)
    else {
        return Ok(json!({
            "status": "blocked",
            "reason": "heartbeat_automation_status_missing",
            "workspace_id": workspace_id,
            "target_id": target_id,
            "automation_file": automation_file,
            "supervisor": supervisor_status(&workspace, Some(target_id))?,
        }));
    };
    let Some(target_thread_id) = automation_file
        .get("target_thread_id")
        .and_then(Value::as_str)
        .map(str::to_owned)
    else {
        return Ok(json!({
            "status": "blocked",
            "reason": "heartbeat_automation_target_thread_missing",
            "workspace_id": workspace_id,
            "target_id": target_id,
            "automation_file": automation_file,
            "supervisor": supervisor_status(&workspace, Some(target_id))?,
        }));
    };
    if target_thread_id != entry.control_plane_thread_id {
        return Ok(json!({
            "status": "blocked",
            "reason": "heartbeat_automation_targets_different_thread",
            "workspace_id": workspace_id,
            "target_id": target_id,
            "recorded_control_plane_thread_id": entry.control_plane_thread_id,
            "automation_target_thread_id": target_thread_id,
            "automation_file": automation_file,
            "supervisor": supervisor_status(&workspace, Some(target_id))?,
        }));
    }
    let previous_status = entry.status.clone();
    let changed = normalize_status(&previous_status) != normalize_status(&actual_status);
    entry.status = actual_status.clone();
    entry.updated_at = now.clone();
    state.updated_at = now;
    write_supervisor_state(&workspace, &state)?;
    Ok(json!({
        "status": if changed { "synced" } else { "unchanged" },
        "workspace_id": workspace_id,
        "target_id": target_id,
        "previous_status": previous_status,
        "actual_status": actual_status,
        "automation_file": automation_file,
        "supervisor": supervisor_status(&workspace, Some(target_id))?,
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
    prompt_language: &str,
    final_response_language: &str,
    result_summary_language: &str,
) -> Result<String> {
    let dirs = ensure_app_dirs()?;
    let profile = normalize_target_profile(profile)?;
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
        "Follow the target repository AGENTS.md files from the assigned worker working directory."
            .to_owned(),
        "Use the runner package working_directory for reading and edits; do not edit repo_path directly."
            .to_owned(),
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
        language_policy_text(
            prompt_language,
            final_response_language,
            result_summary_language,
        )?,
        String::new(),
        autonomy_policy_text(profile)?,
        String::new(),
        discovery_policy_text(),
        String::new(),
        security_policy_text(),
        String::new(),
        approval_policy_text(),
        String::new(),
        integration_policy_text(repo_path, profile),
    ]
    .join("\n"))
}

pub fn add_target(
    workspace: &Path,
    target_id: &str,
    repo_path: &Path,
    profile: &str,
    prompt_language: &str,
    final_response_language: &str,
    result_summary_language: &str,
) -> Result<Value> {
    validate_target_id(target_id)?;
    let profile = normalize_target_profile(profile)?;
    let language = language_policy(
        prompt_language,
        final_response_language,
        result_summary_language,
    )?;
    let repo = repo_path.expand_home()?;
    if !repo.is_dir() {
        bail!("target repo does not exist: {}", display_path(repo_path));
    }
    let workspace = workspace.expand_home()?;
    ensure_app_dirs()?;
    let worktree_path = workspace.join("worktrees").join(target_id);
    let target_config_path = workspace.join("targets").join(format!("{target_id}.toml"));
    let scope_registry_path = target_scopes_path(&workspace, target_id);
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
        target_config_text(
            target_id,
            &repo,
            &workspace_id,
            profile,
            &worktree_path,
            language
                .get("prompt_language")
                .and_then(Value::as_str)
                .context("prompt language is missing")?,
            language
                .get("final_response_language")
                .and_then(Value::as_str)
                .context("final response language is missing")?,
            language
                .get("result_summary_language")
                .and_then(Value::as_str)
                .context("result summary language is missing")?,
        )?,
    )?;
    let scope_registry_action = if scope_registry_path.exists() {
        "preserved"
    } else {
        fs::create_dir_all(
            scope_registry_path
                .parent()
                .context("target scopes path has no parent")?,
        )?;
        fs::write(
            &scope_registry_path,
            target_scopes_text(target_id, &repo, &now),
        )
        .with_context(|| {
            format!(
                "failed to write target scope registry {}",
                display_path(&scope_registry_path)
            )
        })?;
        "created"
    };
    let integration = integration_policy_discovery(&repo, profile);
    Ok(json!({
        "status": "registered",
        "target_id": target_id,
        "workspace": display_path(&workspace),
        "repo_path": display_path(&repo),
        "target_config_path": display_path(&target_config_path),
        "scope_registry": {
            "status": scope_registry_action,
            "path": display_path(&scope_registry_path),
        },
        "worktree_path": display_path(&worktree_path),
        "runtime_state_location": "app_state",
        "worktree_location": "control_workspace",
        "language_policy": language,
        "autonomy": autonomy_policy(profile)?,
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
    let workspace_path: String = conn.query_row(
        "SELECT workspaces.path
         FROM targets
         JOIN workspaces ON workspaces.id = targets.workspace_id
         WHERE targets.id = ?1",
        params![target_id],
        |row| row.get(0),
    )?;
    let scope_registry_path = target_scopes_path(Path::new(&workspace_path), target_id);
    let mut scope_statement = conn.prepare(
        "SELECT scope_id, status, last_scan_head, last_scan_at, last_result_id,
                last_workorder_id, no_findings_streak, finding_count, total_runs,
                last_summary, suggested_action, updated_at
         FROM scope_states
         WHERE target_id = ?1
         ORDER BY scope_id",
    )?;
    let scope_rows = scope_statement.query_map(params![target_id], |row| {
        Ok(json!({
            "scope_id": row.get::<_, String>(0)?,
            "status": row.get::<_, String>(1)?,
            "last_scan_head": row.get::<_, Option<String>>(2)?,
            "last_scan_at": row.get::<_, Option<String>>(3)?,
            "last_result_id": row.get::<_, Option<i64>>(4)?,
            "last_workorder_id": row.get::<_, Option<String>>(5)?,
            "no_findings_streak": row.get::<_, i64>(6)?,
            "finding_count": row.get::<_, i64>(7)?,
            "total_runs": row.get::<_, i64>(8)?,
            "last_summary": row.get::<_, Option<String>>(9)?,
            "suggested_action": row.get::<_, Option<String>>(10)?,
            "updated_at": row.get::<_, String>(11)?,
        }))
    })?;
    let mut scope_states = Vec::new();
    for row in scope_rows {
        scope_states.push(row?);
    }
    let scope_state_count = scope_states.len();
    let object = payload
        .as_object_mut()
        .context("target payload is not an object")?;
    object.insert("status".to_owned(), json!("ok"));
    object.insert("target_id".to_owned(), json!(target_id));
    object.insert("result_count".to_owned(), json!(result_count));
    object.insert("workorder_count".to_owned(), json!(workorder_count));
    object.insert(
        "scope_registry".to_owned(),
        json!({
            "path": display_path(&scope_registry_path),
            "exists": scope_registry_path.is_file(),
        }),
    );
    object.insert("scope_states".to_owned(), json!(scope_states));
    object.insert("scope_state_count".to_owned(), json!(scope_state_count));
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
