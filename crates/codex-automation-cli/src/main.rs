use anyhow::{bail, Context, Result};
use clap::{Args, Parser, Subcommand};
use codex_automation_core::app_dirs::{app_dirs, display_path, ensure_app_dirs, paths_summary};
use codex_automation_core::control;
use codex_automation_core::storage;
use codex_automation_core::workspace;
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command as ProcessCommand;

const DEFAULT_RUNNER_WORKERS: &[&str] = &[
    "repo-maintainer.toml",
    "ops-analyst.toml",
    "release-manager.toml",
    "security-auditor.toml",
];
const SETUP_SKILL_NAME: &str = "codex-automation-setup";

#[derive(Debug, Parser)]
#[command(name = "codex-automation")]
#[command(version)]
#[command(about = "Local-first Codex automation control app")]
struct Cli {
    #[arg(long, global = true)]
    json: bool,
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
enum Command {
    Init(InitArgs),
    Uninstall(UninstallArgs),
    Update(UpdateArgs),
    Doctor,
    Paths(PathsArgs),
    Db {
        #[command(subcommand)]
        command: DbCommand,
    },
    Workspace {
        #[command(subcommand)]
        command: WorkspaceCommand,
    },
    Target {
        #[command(subcommand)]
        command: TargetCommand,
    },
    Heartbeat {
        #[command(subcommand)]
        command: HeartbeatCommand,
    },
    Result {
        #[command(subcommand)]
        command: ResultCommand,
    },
    Workorder {
        #[command(subcommand)]
        command: WorkorderCommand,
    },
    Worker {
        #[command(subcommand)]
        command: WorkerCommand,
    },
    Prompt {
        #[command(subcommand)]
        command: PromptCommand,
    },
    Loop {
        #[command(subcommand)]
        command: LoopCommand,
    },
    Runner {
        #[command(subcommand)]
        command: RunnerCommand,
    },
    Supervisor {
        #[command(subcommand)]
        command: SupervisorCommand,
    },
    Approval {
        #[command(subcommand)]
        command: ApprovalCommand,
    },
}

#[derive(Debug, Args)]
struct InitArgs {
    target: String,
    #[arg(long, default_value = "codex-automation-control")]
    workspace: PathBuf,
    #[arg(long, default_value = "targets")]
    clone_dir: PathBuf,
    #[arg(long)]
    target_id: Option<String>,
    #[arg(long, default_value = "balanced")]
    profile: String,
    #[arg(long, default_value = "en")]
    prompt_language: String,
    #[arg(long, default_value = "ja")]
    final_response_language: String,
    #[arg(long, default_value = "ja")]
    result_summary_language: String,
    #[arg(long)]
    overwrite_workspace: bool,
    #[arg(long)]
    plan: bool,
    #[arg(long)]
    dry_run: bool,
}

#[derive(Debug, Args)]
struct UninstallArgs {
    #[arg(long)]
    remove_app_state: bool,
    #[arg(long)]
    remove_skills: bool,
    #[arg(long)]
    remove_control_workspace: bool,
    #[arg(long)]
    workspace: Option<PathBuf>,
    #[arg(long)]
    codex_home: Option<PathBuf>,
    #[arg(long)]
    yes: bool,
    #[arg(long)]
    dry_run: bool,
}

#[derive(Debug, Args)]
struct UpdateArgs {
    #[arg(long)]
    workspace: Option<PathBuf>,
    #[arg(long)]
    target_id: Option<String>,
    #[arg(long)]
    check: bool,
}

#[derive(Debug, Args)]
struct PathsArgs {
    #[arg(long)]
    workspace: Option<PathBuf>,
}

#[derive(Debug, Subcommand)]
enum DbCommand {
    Doctor,
    Migrate,
}

#[derive(Debug, Subcommand)]
enum WorkspaceCommand {
    Init(WorkspaceInitArgs),
    Status(WorkspaceStatusArgs),
}

#[derive(Debug, Args)]
struct WorkspaceInitArgs {
    path: PathBuf,
    #[arg(long)]
    name: Option<String>,
    #[arg(long)]
    overwrite: bool,
}

#[derive(Debug, Args)]
struct WorkspaceStatusArgs {
    path: Option<PathBuf>,
}

#[derive(Debug, Subcommand)]
enum TargetCommand {
    Add(TargetAddArgs),
    List(TargetListArgs),
    Pack(TargetPackArgs),
    Status(TargetStatusArgs),
    Integrate(TargetIntegrateArgs),
}

#[derive(Debug, Args)]
struct TargetAddArgs {
    id: String,
    #[arg(long)]
    repo: PathBuf,
    #[arg(long)]
    workspace: Option<PathBuf>,
    #[arg(long, default_value = "balanced")]
    profile: String,
    #[arg(long, default_value = "en")]
    prompt_language: String,
    #[arg(long, default_value = "ja")]
    final_response_language: String,
    #[arg(long, default_value = "ja")]
    result_summary_language: String,
}

#[derive(Debug, Args)]
struct TargetListArgs {
    #[arg(long)]
    workspace: Option<PathBuf>,
}

#[derive(Debug, Args)]
struct TargetPackArgs {
    id: String,
}

#[derive(Debug, Args)]
struct TargetStatusArgs {
    id: String,
}

#[derive(Debug, Args)]
struct TargetIntegrateArgs {
    id: String,
    #[arg(long)]
    dry_run: bool,
}

#[derive(Debug, Subcommand)]
enum HeartbeatCommand {
    Run(HeartbeatRunArgs),
}

#[derive(Debug, Args)]
struct HeartbeatRunArgs {
    target_id: String,
    #[arg(long)]
    dry_run: bool,
    #[arg(long)]
    max_dispatches: Option<usize>,
}

#[derive(Debug, Subcommand)]
enum ResultCommand {
    Submit(ResultSubmitArgs),
    List(ResultListArgs),
}

#[derive(Debug, Args)]
struct ResultSubmitArgs {
    target_id: String,
    #[arg(long)]
    from_file: Option<PathBuf>,
    #[arg(long)]
    workorder_id: Option<String>,
    #[arg(long)]
    status: Option<String>,
    #[arg(long)]
    summary: Option<String>,
    #[arg(long)]
    next_action: Option<String>,
}

#[derive(Debug, Args)]
struct ResultListArgs {
    target_id: String,
}

#[derive(Debug, Subcommand)]
enum WorkorderCommand {
    Create(WorkorderCreateArgs),
    List(WorkorderListArgs),
    Status(WorkorderStatusArgs),
}

#[derive(Debug, Args)]
struct WorkorderCreateArgs {
    target_id: String,
    #[arg(long)]
    id: String,
    #[arg(long)]
    kind: String,
    #[arg(long)]
    title: String,
    #[arg(long, default_value = "{}")]
    payload_json: String,
}

#[derive(Debug, Args)]
struct WorkorderListArgs {
    target_id: String,
}

#[derive(Debug, Args)]
struct WorkorderStatusArgs {
    target_id: String,
    workorder_id: String,
}

#[derive(Debug, Subcommand)]
enum WorkerCommand {
    Add(WorkerAddArgs),
    List(WorkerListArgs),
    Status(WorkerStatusArgs),
}

#[derive(Debug, Args)]
struct WorkerAddArgs {
    target_id: String,
    #[arg(long)]
    from_file: PathBuf,
}

#[derive(Debug, Args)]
struct WorkerListArgs {
    target_id: String,
}

#[derive(Debug, Args)]
struct WorkerStatusArgs {
    target_id: String,
    worker_id: String,
}

#[derive(Debug, Subcommand)]
enum PromptCommand {
    Render(PromptRenderArgs),
}

#[derive(Debug, Args)]
struct PromptRenderArgs {
    target_id: String,
    #[arg(long)]
    workorder_id: String,
    #[arg(long)]
    worker: Option<String>,
}

#[derive(Debug, Subcommand)]
enum LoopCommand {
    Run(LoopRunArgs),
}

#[derive(Debug, Args)]
struct LoopRunArgs {
    target_id: String,
    #[arg(long)]
    dry_run: bool,
}

#[derive(Debug, Subcommand)]
enum RunnerCommand {
    Dispatch(RunnerDispatchArgs),
    List(RunnerListArgs),
    Status(RunnerStatusArgs),
    MarkStarted(RunnerMarkStartedArgs),
    ImportResults(RunnerImportResultsArgs),
}

#[derive(Debug, Args)]
struct RunnerDispatchArgs {
    target_id: String,
    #[arg(long)]
    workorder_id: String,
    #[arg(long)]
    worker: Option<String>,
}

#[derive(Debug, Args)]
struct RunnerListArgs {
    target_id: String,
}

#[derive(Debug, Args)]
struct RunnerStatusArgs {
    target_id: String,
    runner_id: i64,
}

#[derive(Debug, Args)]
struct RunnerMarkStartedArgs {
    target_id: String,
    runner_id: i64,
    #[arg(long)]
    thread_id: String,
}

#[derive(Debug, Args)]
struct RunnerImportResultsArgs {
    target_id: String,
}

#[derive(Debug, Subcommand)]
enum SupervisorCommand {
    Handoff(SupervisorHandoffArgs),
    Install(SupervisorInstallArgs),
    Sync(SupervisorSyncArgs),
    Status(SupervisorStatusArgs),
    Automations(SupervisorAutomationsArgs),
}

#[derive(Debug, Args)]
struct SupervisorHandoffArgs {
    target_id: String,
    #[arg(long, default_value = ".")]
    workspace: PathBuf,
}

#[derive(Debug, Args)]
struct SupervisorInstallArgs {
    target_id: String,
    #[arg(long, default_value = ".")]
    workspace: PathBuf,
    #[arg(long)]
    thread_id: String,
    #[arg(long)]
    automation_id: String,
    #[arg(long, default_value = "paused")]
    status: String,
    #[arg(long, default_value = "manual")]
    source: String,
}

#[derive(Debug, Args)]
struct SupervisorSyncArgs {
    target_id: String,
    #[arg(long, default_value = ".")]
    workspace: PathBuf,
}

#[derive(Debug, Args)]
struct SupervisorStatusArgs {
    #[arg(long, default_value = ".")]
    workspace: PathBuf,
    target_id: Option<String>,
}

#[derive(Debug, Args)]
struct SupervisorAutomationsArgs {
    #[arg(long, default_value = ".")]
    workspace: PathBuf,
    target_id: Option<String>,
}

#[derive(Debug, Subcommand)]
enum ApprovalCommand {
    Request(ApprovalRequestArgs),
    List(ApprovalListArgs),
    Record(ApprovalRecordArgs),
}

#[derive(Debug, Args)]
struct ApprovalRequestArgs {
    target_id: String,
    #[arg(long)]
    workorder_id: String,
    #[arg(long)]
    approval_id: Option<String>,
    #[arg(long)]
    reason: String,
}

#[derive(Debug, Args)]
struct ApprovalListArgs {
    target_id: String,
}

#[derive(Debug, Args)]
struct ApprovalRecordArgs {
    target_id: String,
    approval_id: String,
    #[arg(long)]
    decision: String,
    #[arg(long, default_value = "operator")]
    decided_by: String,
    #[arg(long)]
    message: String,
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let payload = run(cli.command)?;
    print_payload(&payload, cli.json)
}

fn run(command: Command) -> Result<Value> {
    match command {
        Command::Init(args) => run_init(args),
        Command::Uninstall(args) => run_uninstall(args),
        Command::Update(args) => run_update(args),
        Command::Doctor => {
            let dirs = ensure_app_dirs()?;
            Ok(json!({"status": "ok", "app_state": dirs.as_json()}))
        }
        Command::Paths(args) => {
            let workspace = args.workspace.as_deref();
            paths_summary(workspace)
        }
        Command::Db { command } => match command {
            DbCommand::Doctor => storage::db_doctor(),
            DbCommand::Migrate => storage::db_migrate(),
        },
        Command::Workspace { command } => match command {
            WorkspaceCommand::Init(args) => {
                workspace::initialize_workspace(&args.path, args.name.as_deref(), args.overwrite)
            }
            WorkspaceCommand::Status(args) => {
                let path = args.path.unwrap_or(std::env::current_dir()?);
                workspace::workspace_status(&path)
            }
        },
        Command::Target { command } => match command {
            TargetCommand::Add(args) => {
                let workspace_path = args.workspace.unwrap_or(std::env::current_dir()?);
                workspace::add_target(
                    &workspace_path,
                    &args.id,
                    &args.repo,
                    &args.profile,
                    &args.prompt_language,
                    &args.final_response_language,
                    &args.result_summary_language,
                )
            }
            TargetCommand::List(args) => {
                let workspace_path = args.workspace.as_deref();
                workspace::list_targets(workspace_path)
            }
            TargetCommand::Pack(args) => {
                let conn = storage::connect()?;
                control::generate_target_pack(&conn, &args.id)
            }
            TargetCommand::Status(args) => workspace::target_status(&args.id),
            TargetCommand::Integrate(args) => {
                let mut conn = storage::connect()?;
                control::integrate_target(&mut conn, &args.id, args.dry_run)
            }
        },
        Command::Heartbeat { command } => match command {
            HeartbeatCommand::Run(args) => {
                let mut conn = storage::connect()?;
                control::run_heartbeat(
                    &mut conn,
                    &args.target_id,
                    args.dry_run,
                    args.max_dispatches,
                )
            }
        },
        Command::Result { command } => match command {
            ResultCommand::Submit(args) => {
                let payload = result_payload(args)?;
                let mut conn = storage::connect()?;
                let target_id = payload
                    .get("_target_id")
                    .and_then(Value::as_str)
                    .context("internal target id is missing")?
                    .to_owned();
                let mut object = payload
                    .as_object()
                    .context("result payload is not an object")?
                    .clone();
                object.remove("_target_id");
                storage::submit_result(&mut conn, &target_id, Value::Object(object))
            }
            ResultCommand::List(args) => {
                let conn = storage::connect()?;
                storage::list_results(&conn, &args.target_id)
            }
        },
        Command::Workorder { command } => match command {
            WorkorderCommand::Create(args) => {
                let conn = storage::connect()?;
                let payload: Value = serde_json::from_str(&args.payload_json)
                    .context("--payload-json must be a JSON object")?;
                control::create_workorder(
                    &conn,
                    &args.target_id,
                    &args.id,
                    &args.kind,
                    &args.title,
                    payload,
                )
            }
            WorkorderCommand::List(args) => {
                let conn = storage::connect()?;
                control::list_workorders(&conn, &args.target_id)
            }
            WorkorderCommand::Status(args) => {
                let conn = storage::connect()?;
                control::get_workorder(&conn, &args.target_id, &args.workorder_id)
            }
        },
        Command::Worker { command } => match command {
            WorkerCommand::Add(args) => {
                let conn = storage::connect()?;
                let payload = worker_payload_from_file(&args.from_file)?;
                control::add_worker(&conn, &args.target_id, payload)
            }
            WorkerCommand::List(args) => {
                let conn = storage::connect()?;
                control::list_workers(&conn, &args.target_id)
            }
            WorkerCommand::Status(args) => {
                let conn = storage::connect()?;
                control::get_worker(&conn, &args.target_id, &args.worker_id)
            }
        },
        Command::Prompt { command } => match command {
            PromptCommand::Render(args) => {
                let conn = storage::connect()?;
                control::render_prompt_for_workorder(
                    &conn,
                    &args.target_id,
                    &args.workorder_id,
                    args.worker.as_deref(),
                )
            }
        },
        Command::Loop { command } => match command {
            LoopCommand::Run(args) => {
                let conn = storage::connect()?;
                control::run_loop_once(&conn, &args.target_id, args.dry_run)
            }
        },
        Command::Runner { command } => match command {
            RunnerCommand::Dispatch(args) => {
                let conn = storage::connect()?;
                control::dispatch_runner_plan(
                    &conn,
                    &args.target_id,
                    &args.workorder_id,
                    args.worker.as_deref(),
                )
            }
            RunnerCommand::List(args) => {
                let conn = storage::connect()?;
                control::list_runner_runs(&conn, &args.target_id)
            }
            RunnerCommand::Status(args) => {
                let conn = storage::connect()?;
                control::get_runner_run(&conn, &args.target_id, args.runner_id)
            }
            RunnerCommand::MarkStarted(args) => {
                let conn = storage::connect()?;
                control::mark_runner_handoff_started(
                    &conn,
                    &args.target_id,
                    args.runner_id,
                    &args.thread_id,
                )
            }
            RunnerCommand::ImportResults(args) => {
                let mut conn = storage::connect()?;
                control::import_runner_results(&mut conn, &args.target_id)
            }
        },
        Command::Supervisor { command } => match command {
            SupervisorCommand::Handoff(args) => run_supervisor_handoff(args),
            SupervisorCommand::Install(args) => workspace::install_supervisor(
                &args.workspace,
                &args.target_id,
                &args.thread_id,
                &args.automation_id,
                &args.status,
                &args.source,
            ),
            SupervisorCommand::Sync(args) => {
                workspace::sync_supervisor_status(&args.workspace, &args.target_id)
            }
            SupervisorCommand::Status(args) => {
                workspace::supervisor_status(&args.workspace, args.target_id.as_deref())
            }
            SupervisorCommand::Automations(args) => {
                workspace::supervisor_automations(&args.workspace, args.target_id.as_deref())
            }
        },
        Command::Approval { command } => match command {
            ApprovalCommand::Request(args) => {
                let conn = storage::connect()?;
                control::request_approval(
                    &conn,
                    &args.target_id,
                    &args.workorder_id,
                    args.approval_id.as_deref(),
                    &args.reason,
                )
            }
            ApprovalCommand::List(args) => {
                let conn = storage::connect()?;
                control::list_approvals(&conn, &args.target_id)
            }
            ApprovalCommand::Record(args) => {
                let conn = storage::connect()?;
                control::record_approval(
                    &conn,
                    &args.target_id,
                    &args.approval_id,
                    &args.decision,
                    &args.decided_by,
                    &args.message,
                )
            }
        },
    }
}

fn run_update(args: UpdateArgs) -> Result<Value> {
    let workspace_path = args.workspace.as_deref();
    let database = if args.check {
        storage::db_doctor()?
    } else {
        storage::db_migrate()?
    };
    let database_check = storage::db_doctor()?;
    let paths = paths_summary(workspace_path)?;
    let workspace_status = if let Some(path) = workspace_path {
        Some(workspace::workspace_status(path)?)
    } else {
        None
    };
    let targets = workspace::list_targets(workspace_path)?;
    let target_status = if let Some(target_id) = args.target_id.as_deref() {
        Some(workspace::target_status(target_id)?)
    } else {
        None
    };
    let target_pack = if !args.check {
        if let Some(target_id) = args.target_id.as_deref() {
            let conn = storage::connect()?;
            Some(control::generate_target_pack(&conn, target_id)?)
        } else {
            None
        }
    } else {
        None
    };
    let heartbeat = if let Some(target_id) = args.target_id.as_deref() {
        let mut conn = storage::connect()?;
        Some(control::run_heartbeat(&mut conn, target_id, true, Some(1))?)
    } else {
        None
    };
    let binary = std::env::current_exe()
        .ok()
        .map(|path| display_path(&path))
        .unwrap_or_else(|| "unknown".to_owned());
    let control_plane_thread =
        if let (Some(workspace), Some(target_id)) = (workspace_path, args.target_id.as_deref()) {
            let conn = storage::connect()?;
            let language_policy = control::target_language_policy(&conn, target_id)?;
            let automations = workspace::supervisor_automations(workspace, Some(target_id))?;
            let heartbeat_status = recommended_heartbeat_status(&automations);
            Some(control_plane_thread_handoff(
                target_id,
                workspace,
                &binary,
                "update",
                &language_policy,
                &heartbeat_status,
                Some(automations),
            ))
        } else {
            None
        };
    Ok(json!({
        "status": if args.check { "checked" } else { "updated" },
        "mode": if args.check { "check" } else { "apply" },
        "version": env!("CARGO_PKG_VERSION"),
        "binary": binary,
        "database": database,
        "database_check": database_check,
        "paths": paths,
        "workspace": workspace_status,
        "targets": targets,
        "target": target_status,
        "target_pack": target_pack,
        "heartbeat": heartbeat,
        "runner_execution": "not_supported",
        "runner_handoff": "codex_app",
        "handoff": {
            "control_plane_thread": control_plane_thread,
        },
    }))
}

fn run_supervisor_handoff(args: SupervisorHandoffArgs) -> Result<Value> {
    let binary = std::env::current_exe()
        .ok()
        .map(|path| display_path(&path))
        .unwrap_or_else(|| "unknown".to_owned());
    let conn = storage::connect()?;
    let language_policy = control::target_language_policy(&conn, &args.target_id)?;
    let automations = workspace::supervisor_automations(&args.workspace, Some(&args.target_id))?;
    let heartbeat_status = recommended_heartbeat_status(&automations);
    let control_plane_thread = control_plane_thread_handoff(
        &args.target_id,
        &args.workspace,
        &binary,
        "handoff",
        &language_policy,
        &heartbeat_status,
        Some(automations.clone()),
    );
    let next_prompt = if heartbeat_status == "PAUSED" {
        "Before creating the Codex App control-plane thread, inspect control_plane_thread.saved_project and automations. Create a fresh PAUSED heartbeat for the new thread, record it with supervisor install, then stop doing orchestration in the setup thread."
    } else {
        "Before creating the Codex App control-plane thread, inspect control_plane_thread.saved_project and automations. Create a fresh ACTIVE heartbeat for the new thread, record it with supervisor install, then stop doing orchestration in the setup thread."
    };
    Ok(json!({
        "status": "ready",
        "target_id": args.target_id,
        "workspace": display_path(&args.workspace),
        "binary": binary,
        "automations": automations,
        "control_plane_thread": control_plane_thread,
        "next_prompt": next_prompt,
    }))
}

fn recommended_heartbeat_status(automations: &Value) -> String {
    automations
        .get("recommended_heartbeat_status")
        .and_then(Value::as_str)
        .filter(|value| !value.trim().is_empty())
        .unwrap_or("ACTIVE")
        .to_owned()
}

fn control_plane_thread_handoff(
    target_id: &str,
    control_workspace: &Path,
    binary_path: &str,
    source: &str,
    language_policy: &Value,
    heartbeat_status: &str,
    automation_scan: Option<Value>,
) -> Value {
    let control_workspace_path = display_path(control_workspace);
    let supervisor_state_path = display_path(&control_workspace.join("control-plane-state.toml"));
    let resume_command = format!(
        "{binary_path} update --workspace {control_workspace_path} --target-id {target_id} --check --json"
    );
    let heartbeat_name = format!("codex-automation-{target_id}-control-plane-heartbeat");
    let record_command_template = format!(
        "{binary_path} supervisor install {target_id} --workspace {control_workspace_path} --thread-id <created_control_plane_thread_id> --automation-id <created_heartbeat_automation_id> --status <created_heartbeat_status> --source {source} --json"
    );
    let sync_command = format!(
        "{binary_path} supervisor sync {target_id} --workspace {control_workspace_path} --json"
    );
    let heartbeat_status = heartbeat_status.trim().to_ascii_uppercase();
    let heartbeat_status = if heartbeat_status == "PAUSED" {
        "PAUSED"
    } else {
        "ACTIVE"
    };
    let activation_default = if heartbeat_status == "PAUSED" {
        "preserve_existing_paused_automation"
    } else {
        "active_after_fresh_setup_execution"
    };
    let completion_gate = if heartbeat_status == "PAUSED" {
        "Before create_thread, inspect saved_project and matching automations. After create_thread succeeds, delete or retire stale matching heartbeat automations, create a fresh PAUSED heartbeat targeting the created control-plane thread because a matching paused automation already exists or the user requested a paused setup, record both ids and the heartbeat status with supervisor install, then verify supervisor status. Treat Codex App PAUSED/ACTIVE as the effective heartbeat status; status-only recorded_status_stale is informational and does not block setup completion."
    } else {
        "Before create_thread, inspect saved_project and matching automations. After create_thread succeeds, delete or retire stale matching heartbeat automations, create a fresh ACTIVE heartbeat targeting the created control-plane thread, record both ids and the heartbeat status with supervisor install, then verify supervisor status. Treat fresh setup execution as authorization to start the recurring heartbeat; use PAUSED only when an existing matching heartbeat is paused or the user explicitly asks for a paused setup. Treat Codex App PAUSED/ACTIVE as the effective heartbeat status; status-only recorded_status_stale is informational and does not block setup completion."
    };
    let after_create = if heartbeat_status == "PAUSED" {
        "Create a fresh PAUSED heartbeat automation for the new control-plane thread, record it with supervisor install, then report the ids, heartbeat status, and stop doing orchestration work in the setup thread."
    } else {
        "Create a fresh ACTIVE heartbeat automation for the new control-plane thread, record it with supervisor install, then report the ids, heartbeat status, and stop doing orchestration work in the setup thread. Use PAUSED only when an existing matching heartbeat is paused or the user explicitly asks for a paused setup."
    };
    json!({
        "status": "ready",
        "source": source,
        "target_id": target_id,
        "control_workspace": control_workspace_path,
        "requires_saved_project": true,
        "saved_project": {
            "required": true,
            "path": control_workspace_path,
            "registration_supported_by_cli": false,
            "registration_supported_by_create_thread": false,
            "reason": "Codex App create_thread requires an existing saved project for project targets.",
            "if_missing": "Ask the user to add this exact control workspace path as a Codex App saved project, then rerun the resume_command. Do not create the thread in a parent workspace project.",
        },
        "codex_app_tool": "create_thread",
        "codex_app_target": {
            "type": "project",
            "projectId": control_workspace_path,
            "environment": {
                "type": "local"
            }
        },
        "project_identity": {
            "expected_project_root": control_workspace_path,
            "must_not_use_parent_workspace": true,
            "reason": "control workspaces can supervise multiple targets and must run as their own Codex App project",
        },
        "supervisor_install": {
            "status": "required",
            "policy": {
                "discard_existing_heartbeats": true,
                "reuse_existing_heartbeat": false,
                "setup_complete_requires_recorded_heartbeat": true,
                "activation_default": activation_default,
                "pause_requires_user_request": heartbeat_status != "PAUSED",
                "pause_allowed_by_existing_paused_automation": heartbeat_status == "PAUSED",
                "reason": "stale heartbeat automations can keep pointing at retired control-plane threads",
            },
            "heartbeat_automation": {
                "codex_app_tool": "automation_update",
                "mode": "create",
                "kind": "heartbeat",
                "name": heartbeat_name,
                "rrule": "FREQ=MINUTELY;INTERVAL=30",
                "status": heartbeat_status,
                "targetThreadId": "<created_control_plane_thread_id>",
                "prompt": render_control_plane_heartbeat_prompt(
                    target_id,
                    &control_workspace_path,
                    binary_path,
                    language_policy,
                ),
            },
            "state_file": supervisor_state_path,
            "record_command_template": record_command_template,
            "sync_command": sync_command,
            "completion_gate": completion_gate,
        },
        "existing_automations": automation_scan,
        "language_policy": language_policy,
        "suggested_title": "codex-automation control plane",
        "initial_prompt": render_control_plane_thread_prompt(
            target_id,
            &control_workspace_path,
            binary_path,
            language_policy,
        ),
        "resume_command": resume_command,
        "after_create": after_create
    })
}

fn language_value<'a>(policy: &'a Value, key: &str, default: &'a str) -> &'a str {
    policy.get(key).and_then(Value::as_str).unwrap_or(default)
}

fn language_label(code: &str) -> String {
    match code {
        "en" | "en-us" | "en-gb" => "English".to_owned(),
        "ja" | "ja-jp" => "Japanese".to_owned(),
        value => value.to_owned(),
    }
}

fn control_plane_language_sentence(policy: &Value) -> String {
    let prompt_language = language_label(language_value(policy, "prompt_language", "en"));
    let final_response_language =
        language_label(language_value(policy, "final_response_language", "ja"));
    let result_summary_language =
        language_label(language_value(policy, "result_summary_language", "ja"));
    format!(
        "Use {prompt_language} for compact operational status and analysis-facing notes. Write final user-facing reports in {final_response_language}. Worker result summaries should be written in {result_summary_language}. Do not translate commands, file paths, code, JSON keys, or literal identifiers."
    )
}

fn control_plane_language_block(policy: &Value) -> String {
    let prompt_language = language_label(language_value(policy, "prompt_language", "en"));
    let final_response_language =
        language_label(language_value(policy, "final_response_language", "ja"));
    let result_summary_language =
        language_label(language_value(policy, "result_summary_language", "ja"));
    format!(
        r#"Language policy:

- Use {prompt_language} for compact operational prompts, intermediate status, and analysis-facing notes.
- Write final user-facing reports in {final_response_language}.
- Ask worker threads to write `codex-automation result submit --summary` values in {result_summary_language}.
- Do not translate commands, file paths, code, JSON keys, or literal identifiers."#
    )
}

fn render_control_plane_heartbeat_prompt(
    target_id: &str,
    control_workspace: &str,
    binary_path: &str,
    language_policy: &Value,
) -> String {
    let language = control_plane_language_sentence(language_policy);
    format!(
        "Run one bounded codex-automation control-plane heartbeat for target `{target_id}`. Confirm the control-plane thread is running from `{control_workspace}`; if the current directory or Git top-level is different, stop and report the incorrect root. Use `{binary_path}` for commands. Reconcile DB, paths, supervisor status, target status, runner list, and result list. Treat the Codex App automation file status as the effective heartbeat status; `recorded_status_stale: true` only means the user manually paused or resumed the heartbeat and does not require `supervisor sync`. If supervisor status reports `target_thread_mismatch: true` or the heartbeat automation file is missing, stop and report the supervisor install problem. Then run one bounded heartbeat. Worker `result submit` now completes the result, workorder, runner, and reusable worker-thread session inline; use `runner import-results` only when a worker could not run the CLI and left a package `result.json`. Do not run `runner refresh`; it is not part of the CLI completion contract. Heartbeat can mark old queued/ready workorders and old `handoff_ready` packages stale, then regenerate work when the target head changed or the handoff lease timed out. Always inspect `heartbeat.handoff_queue.runners`; it lists existing unstarted `handoff_ready` packages even when the same heartbeat also dispatches new packages. If runner packages are `handoff_ready`, read each oldest unstarted package `command.json` and launch every package that is safe for this heartbeat: read-only packages and packages with `command.worktree.mode = per_runner` may run in parallel up to the dispatch limit and worker capacity; packages that edit a shared target worktree must remain single-active. For each package, send only `command.handoff.launch_message`, not the contents of `prompt.md`. When `worker_thread_session.action` is `reuse_existing_thread`, send that launch message to `codex_app_thread.thread_id` with `send_message_to_thread`; otherwise create a new Codex App worker thread with that launch message. Immediately after each send/create succeeds, run `{binary_path} runner mark-started {target_id} <runner-id> --thread-id <worker-thread-id> --json` before launching the next package. If the worker already completed via `result submit`, `mark-started` may return `completed_from_result` after backfilling the worker thread id; treat that as success and do not relaunch the package. Do not edit the canonical target repository directly. Do not push, deploy, delete, migrate, publish, or change provider state unless an explicit workorder payload and approval gate grant that authority. {language}"
    )
}

fn render_control_plane_thread_prompt(
    target_id: &str,
    control_workspace: &str,
    binary_path: &str,
    language_policy: &Value,
) -> String {
    let language = control_plane_language_block(language_policy);
    format!(
        r#"You are the codex-automation control plane for this control workspace.

Initial target: `{target_id}`

Working directory: `{control_workspace}`

Use this binary for all commands unless `codex-automation` resolves to the same install:

`{binary_path}`

{language}

Start with one bounded reconciliation pass:

```bash
pwd
git rev-parse --show-toplevel
{binary_path} db doctor --json
{binary_path} paths --workspace . --json
{binary_path} supervisor status --workspace . {target_id} --json
{binary_path} target status {target_id} --json
{binary_path} runner list {target_id} --json
{binary_path} result list {target_id} --json
{binary_path} heartbeat run {target_id} --json
```

Control-plane duties:

- First verify that `pwd` and `git rev-parse --show-toplevel` resolve to `{control_workspace}`. If this thread is running from a parent workspace project, stop and report the incorrect project root.
- Treat this thread as the long-running supervisor for this control workspace. It may supervise multiple targets; `{target_id}` is only the initial target.
- Treat `control-plane-state.toml` as the local supervisor generation record. If this thread has not been installed with a fresh heartbeat automation, report `pending_supervisor_install`. Treat the Codex App automation file status as the effective heartbeat status. `recorded_status_stale: true` only means the user manually paused or resumed the heartbeat and does not require `supervisor sync`. If supervisor status reports `target_thread_mismatch: true` or the heartbeat automation file is missing, stop and report the supervisor install problem.
- Read `AGENTS.md`, `README.md`, `workers/control-plane.toml`, and `targets/{target_id}.toml` before changing orchestration.
- Do not edit the canonical target repository directly.
- After `heartbeat run`, inspect `handoff_queue.runners` first. It lists existing unstarted `handoff_ready` packages even when the same heartbeat also dispatches new packages.
- When runner packages are `handoff_ready`, read each oldest unstarted package `command.json` and launch every package that is safe for this heartbeat. Read-only packages and packages with `command.worktree.mode = per_runner` may run in parallel up to the dispatch limit and worker capacity. Packages that edit a shared target worktree must remain single-active. Send only `command.handoff.launch_message`, not the contents of `prompt.md`. If `worker_thread_session.action` is `reuse_existing_thread`, send that launch message to `codex_app_thread.thread_id` with `send_message_to_thread`. Otherwise create a new Codex App worker thread in this control workspace project with that launch message. The worker opens `working_directory` and reads `prompt.md` itself.
- Immediately after each `send_message_to_thread` or `create_thread` succeeds, run `{binary_path} runner mark-started {target_id} <runner-id> --thread-id <worker-thread-id> --json`. Confirm that runner status becomes `handoff_started`; if the worker already submitted a result and the command returns `completed_from_result`, treat it as a successful late thread-id backfill and do not relaunch the package. Continue launching other safe packages from the same heartbeat until the safe launch set is exhausted.
- Worker `result submit` closes the result, workorder, runner, and reusable worker-thread session inline. Use `runner import-results` only for fallback package `result.json` ingestion. Do not run `runner refresh`; it is not part of this CLI contract. After result submission or fallback import, inspect `result list` and run one bounded `heartbeat`.
- Do not push, deploy, delete, migrate, or publish unless a workorder payload and approval gate explicitly grant that authority.
- If the Codex App thread tool is unavailable, stop and report that the control plane cannot launch worker packages automatically.

Report the current target status, active workorder, runner package, any `mark-started` result, and any worker thread ids you create.
"#
    )
}

fn run_uninstall(args: UninstallArgs) -> Result<Value> {
    if args.yes && args.dry_run {
        bail!("--yes and --dry-run cannot be used together");
    }
    let requested = args.remove_app_state || args.remove_skills || args.remove_control_workspace;
    if args.yes && !requested {
        bail!("refusing to uninstall without explicit removal flags");
    }
    if args.remove_control_workspace && args.workspace.is_none() {
        bail!("--workspace is required with --remove-control-workspace");
    }
    let dry_run = !args.yes || args.dry_run;
    let include_app_state = args.remove_app_state || !requested;
    let include_skills = args.remove_skills || !requested;
    let include_workspace =
        args.remove_control_workspace || (!requested && args.workspace.is_some());
    let mut actions = Vec::new();
    if include_app_state {
        let dirs = app_dirs()?;
        actions.push(remove_app_state_action(&dirs.state_root, dry_run)?);
    }
    if include_skills {
        actions.push(json!({
            "label": "setup_skill",
            "action": remove_setup_skill_action(args.codex_home.as_deref(), dry_run)?,
        }));
    }
    if include_workspace {
        let workspace = args
            .workspace
            .as_ref()
            .context("internal workspace path is missing")?;
        actions.push(remove_path_action(
            "control_workspace",
            workspace,
            dry_run,
            Some("codex-automation.toml"),
        )?);
    }
    Ok(json!({
        "status": if dry_run { "planned" } else { "ok" },
        "dry_run": dry_run,
        "actions": actions,
        "binary": {
            "removed": false,
            "reason": "binary removal depends on the installer or package manager; use brew uninstall, remove the install.sh destination, or cargo uninstall as appropriate"
        },
        "target_repositories": {
            "removed": false,
            "reason": "target repositories are never removed by codex-automation uninstall"
        }
    }))
}

fn remove_path_action(
    label: &str,
    path: &Path,
    dry_run: bool,
    required_marker: Option<&str>,
) -> Result<Value> {
    let path = expand_path(path)?;
    reject_dangerous_delete_path(&path)?;
    if path.exists() {
        if let Some(marker) = required_marker {
            let marker_path = path.join(marker);
            if !marker_path.is_file() {
                bail!(
                    "refusing to remove {label}; marker is missing: {}",
                    display_path(&marker_path)
                );
            }
        }
    }
    let existed = path.exists();
    let path_kind = path_kind(&path);
    if !dry_run && existed {
        remove_existing_path(&path)?;
    }
    Ok(json!({
        "label": label,
        "path": display_path(&path),
        "kind": path_kind,
        "existed": existed,
        "removed": existed && !dry_run,
        "dry_run": dry_run,
    }))
}

fn remove_app_state_action(path: &Path, dry_run: bool) -> Result<Value> {
    let path = expand_path(path)?;
    reject_dangerous_delete_path(&path)?;
    let existed = path.exists();
    let marker_hits = app_state_marker_hits(&path);
    let basename_matches =
        path.file_name().and_then(|name| name.to_str()) == Some("codex-automation");
    if !dry_run && existed && !basename_matches && marker_hits.is_empty() {
        bail!(
            "refusing to remove app_state; path does not look owned by codex-automation: {}",
            display_path(&path)
        );
    }
    let path_kind = path_kind(&path);
    if !dry_run && existed {
        remove_existing_path(&path)?;
    }
    Ok(json!({
        "label": "app_state",
        "path": display_path(&path),
        "kind": path_kind,
        "existed": existed,
        "removed": existed && !dry_run,
        "dry_run": dry_run,
        "marker_hits": marker_hits,
    }))
}

fn remove_setup_skill_action(codex_home: Option<&Path>, dry_run: bool) -> Result<Value> {
    let codex_home = resolve_codex_home(codex_home)?;
    let destination = codex_home.join("skills").join(SETUP_SKILL_NAME);
    let existed = destination.exists();
    if !dry_run && existed {
        remove_existing_path(&destination)?;
    }
    Ok(json!({
        "status": if dry_run { "planned" } else { "ok" },
        "skill": SETUP_SKILL_NAME,
        "codex_home": display_path(&codex_home),
        "path": display_path(&destination),
        "existed": existed,
        "removed": existed && !dry_run,
        "dry_run": dry_run,
        "restart_required": existed && !dry_run,
    }))
}

fn resolve_codex_home(explicit: Option<&Path>) -> Result<PathBuf> {
    if let Some(path) = explicit {
        return expand_path(path);
    }
    if let Some(raw) = std::env::var_os("CODEX_HOME") {
        if raw.is_empty() {
            bail!("CODEX_HOME is set but empty");
        }
        return Ok(PathBuf::from(raw));
    }
    if let Some(home) = std::env::var_os("HOME") {
        return Ok(PathBuf::from(home).join(".codex"));
    }
    if let Some(profile) = std::env::var_os("USERPROFILE") {
        return Ok(PathBuf::from(profile).join(".codex"));
    }
    bail!("CODEX_HOME, HOME, or USERPROFILE is required to resolve Codex skills")
}

fn app_state_marker_hits(path: &Path) -> Vec<String> {
    ["codex-automation.sqlite", "logs", "artifacts", "backups"]
        .iter()
        .filter(|marker| path.join(marker).exists())
        .map(|marker| (*marker).to_owned())
        .collect()
}

fn path_kind(path: &Path) -> &'static str {
    if path.is_dir() {
        "directory"
    } else if path.is_file() {
        "file"
    } else {
        "missing"
    }
}

fn remove_existing_path(path: &Path) -> Result<()> {
    let metadata = fs::symlink_metadata(path)
        .with_context(|| format!("failed to inspect {}", display_path(path)))?;
    if metadata.is_dir() {
        fs::remove_dir_all(path)
            .with_context(|| format!("failed to remove {}", display_path(path)))?;
    } else {
        fs::remove_file(path)
            .with_context(|| format!("failed to remove {}", display_path(path)))?;
    }
    Ok(())
}

fn reject_dangerous_delete_path(path: &Path) -> Result<()> {
    if path.parent().is_none() {
        bail!("refusing to remove filesystem root: {}", display_path(path));
    }
    if let Some(home) = std::env::var_os("HOME").map(PathBuf::from) {
        if path == home {
            bail!("refusing to remove HOME: {}", display_path(path));
        }
    }
    if let Some(profile) = std::env::var_os("USERPROFILE").map(PathBuf::from) {
        if path == profile {
            bail!("refusing to remove USERPROFILE: {}", display_path(path));
        }
    }
    Ok(())
}

fn run_init(args: InitArgs) -> Result<Value> {
    let control_workspace = expand_path(&args.workspace)?;
    let clone_dir = expand_path(&args.clone_dir)?;
    let profile = workspace::normalize_target_profile(&args.profile)?;
    let language_policy = workspace::language_policy(
        &args.prompt_language,
        &args.final_response_language,
        &args.result_summary_language,
    )?;
    if args.plan || args.dry_run {
        return run_init_plan(args, &control_workspace, &clone_dir);
    }
    let target_record = resolve_target_arg(&args.target, &clone_dir)?;
    let target_path = PathBuf::from(
        target_record
            .get("path")
            .and_then(Value::as_str)
            .context("resolved target path is missing")?,
    );
    let resolved_target_id = if let Some(target_id) = args.target_id {
        target_id
    } else if is_git_url(&args.target) {
        workspace::slugify_id(&repo_name_from_url(&args.target)?)
    } else {
        let name = target_path
            .file_name()
            .and_then(|value| value.to_str())
            .context("target path must have a directory name")?;
        workspace::slugify_id(name)
    };
    let workspace_destination = workspace::workspace_destination_status(&control_workspace)?;
    let target_git_before = control::inspect_git_state(&target_path);

    let doctor_dirs = ensure_app_dirs()?;
    let doctor = json!({"status": "ok", "app_state": doctor_dirs.as_json()});
    let db = storage::db_doctor()?;

    let workspace_config = control_workspace.join("codex-automation.toml");
    let (workspace_action, workspace_payload) = if workspace_config.exists()
        && !args.overwrite_workspace
    {
        ("reused", workspace::workspace_status(&control_workspace)?)
    } else {
        (
            "initialized",
            workspace::initialize_workspace(&control_workspace, None, args.overwrite_workspace)?,
        )
    };
    let workspace_project_boundary =
        workspace::ensure_workspace_project_boundary(&control_workspace)?;

    let target_payload = workspace::add_target(
        &control_workspace,
        &resolved_target_id,
        &target_path,
        profile,
        language_policy
            .get("prompt_language")
            .and_then(Value::as_str)
            .context("prompt language is missing")?,
        language_policy
            .get("final_response_language")
            .and_then(Value::as_str)
            .context("final response language is missing")?,
        language_policy
            .get("result_summary_language")
            .and_then(Value::as_str)
            .context("result summary language is missing")?,
    )?;
    let mut conn = storage::connect()?;
    let mut worker_registrations = Vec::new();
    let mut worker_config_paths = Vec::new();
    for worker_file in DEFAULT_RUNNER_WORKERS {
        let worker_path = control_workspace.join("workers").join(worker_file);
        if !worker_path.is_file() {
            bail!(
                "default worker definition is missing: {}",
                worker_path.to_string_lossy()
            );
        }
        let worker_payload = worker_payload_from_file(&worker_path)?;
        worker_config_paths.push(worker_path.to_string_lossy().to_string());
        worker_registrations.push(control::add_worker(
            &conn,
            &resolved_target_id,
            worker_payload,
        )?);
    }
    let target_pack = control::generate_target_pack(&conn, &resolved_target_id)?;
    let heartbeat = control::run_heartbeat(&mut conn, &resolved_target_id, false, Some(1))?;
    let target_status = workspace::target_status(&resolved_target_id)?;
    let target_git_after = control::inspect_git_state(&target_path);
    let target_git_unchanged = target_git_before == target_git_after;
    let paths = paths_summary(Some(&control_workspace))?;
    let targets = workspace::list_targets(Some(&control_workspace))?;
    let app_state = paths.get("app_state").cloned().unwrap_or(Value::Null);
    let target_config_path = target_payload
        .get("target_config_path")
        .cloned()
        .unwrap_or(Value::Null);
    let binary_path = std::env::current_exe()
        .ok()
        .map(|path| path.to_string_lossy().into_owned())
        .unwrap_or_else(|| "unknown".to_owned());
    let automations =
        workspace::supervisor_automations(&control_workspace, Some(&resolved_target_id))?;
    let heartbeat_status = recommended_heartbeat_status(&automations);
    let control_plane_thread = control_plane_thread_handoff(
        &resolved_target_id,
        &control_workspace,
        &binary_path,
        "init",
        &language_policy,
        &heartbeat_status,
        Some(automations.clone()),
    );
    let next_prompt = if heartbeat_status == "PAUSED" {
        "Before creating the Codex App control-plane thread, inspect handoff.control_plane_thread.saved_project and handoff.existing_automations. Create a fresh PAUSED heartbeat for the new thread, record it with supervisor install, then stop doing orchestration in the setup thread."
    } else {
        "Before creating the Codex App control-plane thread, inspect handoff.control_plane_thread.saved_project and handoff.existing_automations. Create a fresh ACTIVE heartbeat for the new thread, record it with supervisor install, then stop doing orchestration in the setup thread."
    };

    Ok(json!({
        "status": "ready_for_handoff",
        "target": target_record,
        "target_id": resolved_target_id,
        "setup_skill": {
            "status": "external",
            "skill": SETUP_SKILL_NAME,
            "reason": "setup skill is distributed as a release asset and is not embedded in the binary",
        },
        "doctor": doctor,
        "db": db,
        "workspace_destination": workspace_destination,
        "target_git": {
            "before": target_git_before,
            "after": target_git_after,
            "unchanged": target_git_unchanged,
        },
        "workspace_action": workspace_action,
        "workspace": workspace_payload,
        "workspace_project_boundary": workspace_project_boundary,
        "target_registration": target_payload,
        "worker_registrations": worker_registrations,
        "target_pack": target_pack,
        "heartbeat": heartbeat,
        "target_status": target_status,
        "paths": paths,
        "targets": targets,
        "handoff": {
            "control_workspace": control_workspace.to_string_lossy(),
            "app_state": app_state,
            "binary_path": binary_path,
            "target_config_path": target_config_path,
            "worker_config_paths": worker_config_paths,
            "control_plane_thread": control_plane_thread,
            "existing_automations": automations,
            "next_prompt": next_prompt,
        },
    }))
}

fn run_init_plan(args: InitArgs, control_workspace: &Path, clone_dir: &Path) -> Result<Value> {
    let profile = workspace::normalize_target_profile(&args.profile)?;
    let language_policy = workspace::language_policy(
        &args.prompt_language,
        &args.final_response_language,
        &args.result_summary_language,
    )?;
    let target_record = plan_target_arg(&args.target, clone_dir)?;
    let target_path = PathBuf::from(
        target_record
            .get("path")
            .and_then(Value::as_str)
            .context("planned target path is missing")?,
    );
    let resolved_target_id = if let Some(target_id) = args.target_id {
        target_id
    } else if is_git_url(&args.target) {
        workspace::slugify_id(&repo_name_from_url(&args.target)?)
    } else {
        let name = target_path
            .file_name()
            .and_then(|value| value.to_str())
            .context("target path must have a directory name")?;
        workspace::slugify_id(name)
    };
    let dirs = app_dirs()?;
    let workspace_destination = workspace::workspace_destination_status(control_workspace)?;
    let integration = if target_path.is_dir() {
        workspace::integration_policy_discovery(&target_path, profile)
    } else {
        json!({
            "status": "unavailable",
            "reason": "target path does not exist yet",
        })
    };
    let autonomy = workspace::autonomy_policy(profile)?;
    let workspace_config = control_workspace.join("codex-automation.toml");
    let target_config = control_workspace
        .join("targets")
        .join(format!("{resolved_target_id}.toml"));
    let worker_config_paths: Vec<String> = DEFAULT_RUNNER_WORKERS
        .iter()
        .map(|file| {
            control_workspace
                .join("workers")
                .join(file)
                .to_string_lossy()
                .into_owned()
        })
        .collect();
    Ok(json!({
        "status": "planned",
        "dry_run": true,
        "target": target_record,
        "target_id": resolved_target_id,
        "profile": profile,
        "language_policy": language_policy,
        "autonomy": autonomy,
        "writes": {
            "control_workspace": {
                "path": control_workspace.to_string_lossy(),
                "exists": control_workspace.exists(),
                "destination_status": workspace_destination,
                "config_path": workspace_config.to_string_lossy(),
                "target_config_path": target_config.to_string_lossy(),
                "worker_config_paths": worker_config_paths,
            },
            "app_state": dirs.as_json(),
            "target_repo": {
                "path": target_path.to_string_lossy(),
                "will_write": false,
                "git": control::inspect_git_state(&target_path),
                "integration": integration,
            },
        },
        "planned_actions": [
            "run doctor and db doctor",
            "initialize or reuse the thin control workspace",
            "register the target in SQLite",
            "write targets/<id>.toml and default workers in the control workspace",
            "generate target pack under OS app-state artifacts",
            "create the first repo_discovery workorder",
            "create a Codex App handoff package without launching Codex processes"
        ],
    }))
}

fn is_git_url(value: &str) -> bool {
    value.contains("://") || value.starts_with("git@")
}

fn repo_name_from_url(url: &str) -> Result<String> {
    let trimmed = url.trim_end_matches('/');
    let without_git = trimmed.strip_suffix(".git").unwrap_or(trimmed);
    let Some(name) = without_git.rsplit(['/', ':']).next() else {
        bail!("cannot derive repository name from URL: {url}");
    };
    if name.is_empty() {
        bail!("cannot derive repository name from URL: {url}");
    }
    Ok(name.to_owned())
}

fn resolve_target_arg(target: &str, clone_dir: &Path) -> Result<Value> {
    if is_git_url(target) {
        return clone_or_pull(target, clone_dir);
    }
    let path = expand_path(Path::new(target))?;
    if !path.is_dir() {
        bail!(
            "target repository does not exist: {}",
            path.to_string_lossy()
        );
    }
    Ok(json!({
        "kind": "local_path",
        "action": "resolved",
        "path": path.to_string_lossy(),
    }))
}

fn plan_target_arg(target: &str, clone_dir: &Path) -> Result<Value> {
    if is_git_url(target) {
        let destination = clone_dir.join(repo_name_from_url(target)?);
        return Ok(json!({
            "kind": "git_url",
            "action": if destination.exists() { "would_pull" } else { "would_clone" },
            "url": target,
            "path": destination.to_string_lossy(),
            "exists": destination.exists(),
        }));
    }
    let path = expand_path(Path::new(target))?;
    Ok(json!({
        "kind": "local_path",
        "action": "would_resolve",
        "path": path.to_string_lossy(),
        "exists": path.is_dir(),
    }))
}

fn clone_or_pull(url: &str, clone_dir: &Path) -> Result<Value> {
    fs::create_dir_all(clone_dir)
        .with_context(|| format!("failed to create {}", clone_dir.to_string_lossy()))?;
    let destination = clone_dir.join(repo_name_from_url(url)?);
    if destination.exists() {
        if !destination.join(".git").is_dir() {
            bail!(
                "checkout path exists but is not a Git repo: {}",
                destination.to_string_lossy()
            );
        }
        let command = run_process("git", &["pull", "--ff-only"], &destination)?;
        return Ok(json!({
            "kind": "git_url",
            "action": "pulled",
            "url": url,
            "path": destination.to_string_lossy(),
            "command": command,
        }));
    }
    let destination_text = destination.to_string_lossy().into_owned();
    let command = run_process("git", &["clone", url, &destination_text], clone_dir)?;
    Ok(json!({
        "kind": "git_url",
        "action": "cloned",
        "url": url,
        "path": destination.to_string_lossy(),
        "command": command,
    }))
}

fn run_process(program: &str, args: &[&str], cwd: &Path) -> Result<Value> {
    let output = ProcessCommand::new(program)
        .args(args)
        .current_dir(cwd)
        .output()
        .with_context(|| format!("failed to run {program}"))?;
    let stdout = String::from_utf8_lossy(&output.stdout).trim().to_owned();
    let stderr = String::from_utf8_lossy(&output.stderr).trim().to_owned();
    if !output.status.success() {
        bail!(
            "command failed: {} {} (cwd: {})\nstdout: {}\nstderr: {}",
            program,
            args.join(" "),
            cwd.to_string_lossy(),
            stdout,
            stderr
        );
    }
    Ok(json!({
        "program": program,
        "args": args,
        "cwd": cwd.to_string_lossy(),
        "status": output.status.code().unwrap_or(0),
        "stdout": stdout,
        "stderr": stderr,
    }))
}

fn expand_path(path: &Path) -> Result<PathBuf> {
    let raw = path.to_string_lossy();
    let expanded = if raw == "~" || raw.starts_with("~/") {
        let home = std::env::var_os("HOME").context("HOME is required for ~ expansion")?;
        let suffix = raw.strip_prefix("~/").unwrap_or("");
        PathBuf::from(home).join(suffix)
    } else if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir()?.join(path)
    };
    Ok(expanded.canonicalize().unwrap_or(expanded))
}

fn worker_payload_from_file(path: &PathBuf) -> Result<Value> {
    let text = fs::read_to_string(path)
        .with_context(|| format!("failed to read worker file {}", path.to_string_lossy()))?;
    let value: toml::Value = text
        .parse()
        .with_context(|| format!("worker file is not valid TOML: {}", path.to_string_lossy()))?;
    serde_json::to_value(value).context("failed to convert worker TOML to JSON")
}

fn result_payload(args: ResultSubmitArgs) -> Result<Value> {
    let mut payload = if let Some(path) = args.from_file {
        let text = fs::read_to_string(&path)
            .with_context(|| format!("failed to read result file {}", path.to_string_lossy()))?;
        let value: Value = serde_json::from_str(&text).with_context(|| {
            format!("result file is not valid JSON: {}", path.to_string_lossy())
        })?;
        if !value.is_object() {
            anyhow::bail!("result file must contain a JSON object");
        }
        value
    } else {
        json!({
            "workorder_id": args.workorder_id.context("--workorder-id is required unless --from-file is used")?,
            "status": args.status.context("--status is required unless --from-file is used")?,
            "summary": args.summary.context("--summary is required unless --from-file is used")?,
            "next_action": args.next_action.context("--next-action is required unless --from-file is used")?,
        })
    };
    let object = payload
        .as_object_mut()
        .context("result payload is not an object")?;
    object.insert("_target_id".to_owned(), json!(args.target_id));
    Ok(payload)
}

fn print_payload(payload: &Value, as_json: bool) -> Result<()> {
    if as_json {
        println!("{}", serde_json::to_string_pretty(payload)?);
    } else if let Some(status) = payload.get("status").and_then(Value::as_str) {
        println!("{status}");
    } else {
        println!("ok");
    }
    Ok(())
}
