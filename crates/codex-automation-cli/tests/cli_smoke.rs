use assert_cmd::Command;
use serde_json::Value;
use std::path::Path;
use std::process::Command as StdCommand;
use tempfile::TempDir;

fn run_json(args: &[&str], app_home: &Path) -> Value {
    run_json_with_env(args, app_home, &[])
}

fn run_json_with_env(args: &[&str], app_home: &Path, extra_env: &[(&str, &str)]) -> Value {
    let mut command = Command::cargo_bin("codex-automation").expect("binary should build");
    command
        .args(args)
        .arg("--json")
        .env("CODEX_AUTOMATION_HOME", app_home);
    for (key, value) in extra_env {
        command.env(key, value);
    }
    let output = command.assert().success().get_output().stdout.clone();
    serde_json::from_slice(&output).expect("command should print JSON")
}

fn run_failure(args: &[&str], app_home: &Path) -> String {
    let mut command = Command::cargo_bin("codex-automation").expect("binary should build");
    let output = command
        .args(args)
        .arg("--json")
        .env("CODEX_AUTOMATION_HOME", app_home)
        .assert()
        .failure()
        .get_output()
        .stderr
        .clone();
    String::from_utf8(output).expect("stderr should be utf8")
}

fn git(path: &Path, args: &[&str]) {
    let output = StdCommand::new("git")
        .arg("-C")
        .arg(path)
        .args(args)
        .output()
        .expect("git should run");
    assert!(
        output.status.success(),
        "git {:?} failed: {}{}",
        args,
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
}

fn git_output(path: &Path, args: &[&str]) -> String {
    let output = StdCommand::new("git")
        .arg("-C")
        .arg(path)
        .args(args)
        .output()
        .expect("git should run");
    assert!(
        output.status.success(),
        "git {:?} failed: {}{}",
        args,
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    String::from_utf8(output.stdout)
        .expect("git output should be utf8")
        .trim()
        .to_owned()
}

fn init_git_repo(path: &Path) {
    git(path, &["init"]);
    git(path, &["config", "user.email", "codex@example.test"]);
    git(path, &["config", "user.name", "Codex Test"]);
    git(path, &["add", "."]);
    git(path, &["commit", "-m", "initial"]);
}

#[test]
fn cli_prints_version() {
    let mut command = Command::cargo_bin("codex-automation").expect("binary should build");
    let output = command
        .arg("--version")
        .assert()
        .success()
        .get_output()
        .stdout
        .clone();
    let text = String::from_utf8(output).expect("version output should be utf-8");
    assert!(text.contains(env!("CARGO_PKG_VERSION")));
}

#[test]
fn cli_init_bootstraps_workspace_without_embedded_skill() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let init_codex_home = temp.path().join("init-codex-home");
    let workspace = temp.path().join("codex-automation-control");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);

    let plan = run_json(
        &[
            "init",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--target-id",
            "demo-init",
            "--profile",
            "observe",
            "--plan",
        ],
        &app_home,
    );
    assert_eq!(plan["status"], "planned");
    assert_eq!(plan["target_id"], "demo-init");
    assert_eq!(plan["profile"], "observe");
    assert_eq!(plan["language_policy"]["prompt_language"], "en");
    assert_eq!(plan["language_policy"]["final_response_language"], "ja");
    assert_eq!(plan["language_policy"]["result_summary_language"], "ja");
    assert_eq!(plan["autonomy"]["can_edit_worktree"], false);
    assert_eq!(plan["autonomy"]["can_integrate"], false);
    assert_eq!(plan["autonomy"]["can_edit_local_high_risk_paths"], false);
    assert_eq!(plan["writes"]["target_repo"]["will_write"], false);
    assert_eq!(
        plan["writes"]["control_workspace"]["destination_status"]["collision"],
        false
    );
    assert!(!workspace.exists());
    assert!(!app_home.exists());

    let profile_error = run_failure(
        &[
            "init",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--target-id",
            "demo-init",
            "--profile",
            "release",
            "--plan",
        ],
        &app_home,
    );
    assert!(profile_error.contains("invalid target profile: release"));

    let language_error = run_failure(
        &[
            "init",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--target-id",
            "demo-init",
            "--final-response-language",
            "ja jp",
            "--plan",
        ],
        &app_home,
    );
    assert!(language_error.contains("final_response_language language code"));

    let source_like_workspace = temp.path().join("codex-automation-source-like");
    std::fs::create_dir(&source_like_workspace).expect("source-like workspace dir");
    std::fs::write(source_like_workspace.join("Cargo.toml"), "[workspace]\n")
        .expect("source-like marker");
    let error = run_failure(
        &[
            "init",
            target.to_str().expect("target path"),
            "--workspace",
            source_like_workspace
                .to_str()
                .expect("source-like workspace path"),
            "--target-id",
            "demo-init",
            "--profile",
            "observe",
        ],
        &app_home,
    );
    assert!(error.contains("refusing to initialize control workspace"));
    assert!(error.contains("existing_directory_looks_like_source_repo"));

    let init_codex_home_text = init_codex_home.to_str().expect("init codex home");
    let setup_skill = init_codex_home
        .join("skills")
        .join("codex-automation-setup");
    std::fs::create_dir_all(&setup_skill).expect("setup skill dir");
    std::fs::write(setup_skill.join("SKILL.md"), "name: codex-automation-setup")
        .expect("setup skill marker");

    let init = run_json_with_env(
        &[
            "init",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--target-id",
            "demo-init",
            "--profile",
            "observe",
        ],
        &app_home,
        &[("CODEX_HOME", init_codex_home_text)],
    );
    assert_eq!(init["status"], "ready_for_handoff");
    assert_eq!(init["target_id"], "demo-init");
    assert_eq!(init["setup_skill"]["status"], "external");
    assert_eq!(init["workspace_action"], "initialized");
    assert_eq!(init["workspace"]["project_boundary"]["mode"], "git_root");
    assert_eq!(
        init["workspace_project_boundary"]["mode"],
        "existing_git_root"
    );
    assert_eq!(init["target_registration"]["status"], "registered");
    assert_eq!(
        init["target_registration"]["scope_registry"]["status"],
        "created"
    );
    assert_eq!(
        init["target_registration"]["language_policy"]["prompt_language"],
        "en"
    );
    assert_eq!(
        init["target_registration"]["language_policy"]["final_response_language"],
        "ja"
    );
    assert_eq!(
        init["target_registration"]["language_policy"]["result_summary_language"],
        "ja"
    );
    assert_eq!(init["workspace_destination"]["collision"], false);
    assert_eq!(init["target_git"]["unchanged"], true);
    assert_eq!(init["worker_registrations"].as_array().unwrap().len(), 4);
    assert!(init["worker_registrations"]
        .as_array()
        .unwrap()
        .iter()
        .all(|worker| worker["status"] == "registered"));
    assert!(init["worker_registrations"]
        .as_array()
        .unwrap()
        .iter()
        .any(|worker| worker["worker_id"] == "security-auditor"));
    assert_eq!(init["target_pack"]["status"], "generated");
    assert_eq!(init["heartbeat"]["status"], "ok");
    assert_eq!(init["heartbeat"]["runner_execution"], "package_only");
    assert!(init["handoff"]["binary_path"].as_str().is_some());
    assert!(init["handoff"]["next_prompt"]
        .as_str()
        .expect("next prompt")
        .contains("inspect handoff.control_plane_thread.saved_project"));
    assert_eq!(init["handoff"]["existing_automations"]["matching_count"], 0);
    assert_eq!(
        init["handoff"]["control_plane_thread"]["codex_app_tool"],
        "create_thread"
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["requires_saved_project"],
        true
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["saved_project"]["path"],
        workspace.to_str().expect("workspace path")
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["saved_project"]["registration_supported_by_cli"],
        false
    );
    assert!(init["handoff"]["control_plane_thread"]["resume_command"]
        .as_str()
        .expect("resume command")
        .contains("update --workspace"));
    assert_eq!(
        init["handoff"]["control_plane_thread"]["supervisor_install"]["status"],
        "required"
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["supervisor_install"]["policy"]
            ["discard_existing_heartbeats"],
        true
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["supervisor_install"]["policy"]
            ["activation_default"],
        "active_after_fresh_setup_execution"
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["supervisor_install"]["policy"]
            ["pause_requires_user_request"],
        true
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["supervisor_install"]["heartbeat_automation"]
            ["status"],
        "ACTIVE"
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["existing_automations"]["matching_count"],
        0
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["supervisor_install"]["heartbeat_automation"]
            ["codex_app_tool"],
        "automation_update"
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["supervisor_install"]["heartbeat_automation"]
            ["mode"],
        "create"
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["supervisor_install"]["heartbeat_automation"]
            ["rrule"],
        "FREQ=MINUTELY;INTERVAL=30"
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["supervisor_install"]["heartbeat_automation"]
            ["targetThreadId"],
        "<created_control_plane_thread_id>"
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["language_policy"]["final_response_language"],
        "ja"
    );
    assert!(
        init["handoff"]["control_plane_thread"]["supervisor_install"]["heartbeat_automation"]
            ["prompt"]
            .as_str()
            .expect("heartbeat prompt")
            .contains("Write final user-facing reports in Japanese")
    );
    assert!(
        init["handoff"]["control_plane_thread"]["supervisor_install"]["record_command_template"]
            .as_str()
            .expect("record command")
            .contains("supervisor install demo-init")
    );
    assert!(
        init["handoff"]["control_plane_thread"]["supervisor_install"]["sync_command"]
            .as_str()
            .expect("sync command")
            .contains("supervisor sync demo-init")
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["codex_app_target"]["projectId"],
        workspace.to_str().expect("workspace path")
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["codex_app_target"]["environment"]["type"],
        "local"
    );
    let control_plane_prompt = init["handoff"]["control_plane_thread"]["initial_prompt"]
        .as_str()
        .expect("control-plane prompt");
    assert!(control_plane_prompt.contains("codex-automation control plane"));
    assert!(control_plane_prompt.contains("runner list demo-init"));
    assert!(control_plane_prompt.contains("supervisor status --workspace . demo-init"));
    assert!(control_plane_prompt.contains("pending_supervisor_install"));
    assert!(control_plane_prompt.contains("recorded_status_stale"));
    assert!(control_plane_prompt.contains("target_thread_mismatch"));
    assert!(control_plane_prompt.contains("launch every package that is safe"));
    assert!(control_plane_prompt.contains("runner mark-started demo-init"));
    assert!(control_plane_prompt.contains("Do not run `runner refresh`"));
    assert!(control_plane_prompt.contains("command.worktree.mode = per_runner"));
    assert!(control_plane_prompt.contains("reuse_existing_thread"));
    assert!(control_plane_prompt.contains("multiple targets"));
    assert!(control_plane_prompt.contains("Language policy:"));
    assert!(control_plane_prompt.contains("Use English for compact operational prompts"));
    assert!(control_plane_prompt.contains("Write final user-facing reports in Japanese"));
    assert_eq!(
        init["handoff"]["control_plane_thread"]["project_identity"]["expected_project_root"],
        workspace.to_str().expect("workspace path")
    );
    assert_eq!(
        init["handoff"]["control_plane_thread"]["project_identity"]
            ["must_not_use_parent_workspace"],
        true
    );
    assert!(workspace.join("codex-automation.toml").is_file());
    assert!(workspace.join("control-plane-state.toml").is_file());
    assert!(workspace.join(".git").is_dir());
    assert_eq!(
        std::fs::read_to_string(workspace.join(".gitignore")).expect("workspace gitignore"),
        "worktrees/\n"
    );
    let workspace_git_root = git_output(&workspace, &["rev-parse", "--show-toplevel"]);
    assert_eq!(
        workspace_git_root,
        workspace
            .canonicalize()
            .expect("workspace canonical path")
            .to_string_lossy()
    );
    assert!(workspace.join("targets").join("demo-init.toml").is_file());
    assert!(workspace
        .join("targets")
        .join("demo-init.scopes.toml")
        .is_file());
    assert!(app_home.join("codex-automation.sqlite").is_file());
    assert!(setup_skill.join("SKILL.md").is_file());
    assert!(!target.join(".codex-automation").exists());

    let handoff_only = run_json_with_env(
        &[
            "supervisor",
            "handoff",
            "demo-init",
            "--workspace",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
        &[("CODEX_HOME", init_codex_home_text)],
    );
    assert_eq!(handoff_only["status"], "ready");
    assert_eq!(handoff_only["target_id"], "demo-init");
    assert_eq!(handoff_only["automations"]["matching_count"], 0);
    assert!(handoff_only["next_prompt"]
        .as_str()
        .expect("handoff-only next prompt")
        .contains("inspect control_plane_thread.saved_project and automations"));
    assert!(handoff_only["control_plane_thread"]["initial_prompt"]
        .as_str()
        .expect("handoff prompt")
        .contains("codex-automation control plane"));
    assert!(handoff_only["control_plane_thread"]["initial_prompt"]
        .as_str()
        .expect("handoff prompt")
        .contains("Do not run `runner refresh`"));
    assert!(handoff_only["target_pack"].is_null());
    assert!(handoff_only["heartbeat"].is_null());

    let supervisor_installed = run_json(
        &[
            "supervisor",
            "install",
            "demo-init",
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--thread-id",
            "thread-new",
            "--automation-id",
            "heartbeat-new",
            "--source",
            "test",
        ],
        &app_home,
    );
    assert_eq!(supervisor_installed["status"], "installed");
    assert_eq!(
        supervisor_installed["supervisor"]["targets"][0]["control_plane_thread_id"],
        "thread-new"
    );
    assert_eq!(
        supervisor_installed["supervisor"]["targets"][0]["generation"],
        1
    );
    assert_eq!(
        supervisor_installed["supervisor"]["targets"][0]["status"],
        "paused"
    );
    assert_eq!(
        supervisor_installed["supervisor"]["targets"][0]["recorded_status"],
        "paused"
    );

    let automation_dir = init_codex_home.join("automations").join("heartbeat-new");
    std::fs::create_dir_all(&automation_dir).expect("automation dir");
    std::fs::write(
        automation_dir.join("automation.toml"),
        r#"version = 1
id = "heartbeat-new"
kind = "heartbeat"
name = "heartbeat-new"
status = "ACTIVE"
rrule = "FREQ=MINUTELY;INTERVAL=30"
target_thread_id = "thread-new"
"#,
    )
    .expect("automation file");
    let automation_scan = run_json_with_env(
        &[
            "supervisor",
            "automations",
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "demo-init",
        ],
        &app_home,
        &[("CODEX_HOME", init_codex_home_text)],
    );
    assert_eq!(automation_scan["matching_count"], 1);
    assert_eq!(automation_scan["automations"][0]["relationship"], "current");
    assert_eq!(automation_scan["recommended_heartbeat_status"], "ACTIVE");

    let paused_automation_dir = init_codex_home
        .join("automations")
        .join("codex-automation-demo-init-control-plane-heartbeat-old");
    std::fs::create_dir_all(&paused_automation_dir).expect("paused automation dir");
    std::fs::write(
        paused_automation_dir.join("automation.toml"),
        r#"version = 1
id = "codex-automation-demo-init-control-plane-heartbeat-old"
kind = "heartbeat"
name = "codex-automation-demo-init-control-plane-heartbeat-old"
status = "PAUSED"
rrule = "FREQ=MINUTELY;INTERVAL=30"
target_thread_id = "thread-old"
"#,
    )
    .expect("paused automation file");
    let paused_scan = run_json_with_env(
        &[
            "supervisor",
            "automations",
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "demo-init",
        ],
        &app_home,
        &[("CODEX_HOME", init_codex_home_text)],
    );
    assert_eq!(paused_scan["matching_count"], 2);
    assert_eq!(paused_scan["paused_matching_count"], 1);
    assert_eq!(paused_scan["recommended_heartbeat_status"], "PAUSED");
    let paused_handoff = run_json_with_env(
        &[
            "supervisor",
            "handoff",
            "demo-init",
            "--workspace",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
        &[("CODEX_HOME", init_codex_home_text)],
    );
    assert_eq!(
        paused_handoff["control_plane_thread"]["supervisor_install"]["heartbeat_automation"]
            ["status"],
        "PAUSED"
    );
    assert_eq!(
        paused_handoff["control_plane_thread"]["supervisor_install"]["policy"]
            ["activation_default"],
        "preserve_existing_paused_automation"
    );
    assert_eq!(
        paused_handoff["control_plane_thread"]["supervisor_install"]["policy"]
            ["pause_requires_user_request"],
        false
    );
    assert_eq!(
        paused_handoff["control_plane_thread"]["supervisor_install"]["policy"]
            ["pause_allowed_by_existing_paused_automation"],
        true
    );
    let supervisor_mismatch = run_json_with_env(
        &[
            "supervisor",
            "status",
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "demo-init",
        ],
        &app_home,
        &[("CODEX_HOME", init_codex_home_text)],
    );
    assert_eq!(supervisor_mismatch["targets"][0]["status"], "ACTIVE");
    assert_eq!(
        supervisor_mismatch["targets"][0]["recorded_status"],
        "paused"
    );
    assert_eq!(
        supervisor_mismatch["targets"][0]["status_source"],
        "automation_file"
    );
    assert_eq!(
        supervisor_mismatch["targets"][0]["recorded_status_stale"],
        true
    );
    assert_eq!(supervisor_mismatch["targets"][0]["status_mismatch"], false);
    assert_eq!(
        supervisor_mismatch["targets"][0]["target_thread_mismatch"],
        false
    );
    let supervisor_synced = run_json_with_env(
        &[
            "supervisor",
            "sync",
            "demo-init",
            "--workspace",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
        &[("CODEX_HOME", init_codex_home_text)],
    );
    assert_eq!(supervisor_synced["status"], "synced");
    assert_eq!(supervisor_synced["previous_status"], "paused");
    assert_eq!(supervisor_synced["actual_status"], "ACTIVE");
    assert_eq!(
        supervisor_synced["supervisor"]["targets"][0]["recorded_status"],
        "ACTIVE"
    );
    assert_eq!(
        supervisor_synced["supervisor"]["targets"][0]["status_mismatch"],
        false
    );
    assert_eq!(
        supervisor_synced["supervisor"]["targets"][0]["recorded_status_stale"],
        false
    );

    let supervisor_reinstalled = run_json(
        &[
            "supervisor",
            "install",
            "demo-init",
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--thread-id",
            "thread-next",
            "--automation-id",
            "heartbeat-next",
            "--source",
            "test",
        ],
        &app_home,
    );
    assert_eq!(
        supervisor_reinstalled["supervisor"]["targets"][0]["generation"],
        2
    );
    assert!(
        supervisor_reinstalled["supervisor"]["targets"][0]["retired_thread_ids"]
            .as_array()
            .expect("retired thread ids")
            .iter()
            .any(|value| value == "thread-new")
    );
    assert!(
        supervisor_reinstalled["supervisor"]["targets"][0]["retired_automation_ids"]
            .as_array()
            .expect("retired automation ids")
            .iter()
            .any(|value| value == "heartbeat-new")
    );

    let uninstall_plan = run_json_with_env(
        &[
            "uninstall",
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--codex-home",
            init_codex_home_text,
        ],
        &app_home,
        &[("CODEX_HOME", init_codex_home_text)],
    );
    assert_eq!(uninstall_plan["status"], "planned");
    assert_eq!(uninstall_plan["dry_run"], true);
    assert!(workspace.join("codex-automation.toml").is_file());
    assert!(workspace.join("control-plane-state.toml").is_file());
    assert!(app_home.join("codex-automation.sqlite").is_file());
    assert!(init_codex_home
        .join("skills")
        .join("codex-automation-setup")
        .join("SKILL.md")
        .is_file());

    let uninstalled = run_json_with_env(
        &[
            "uninstall",
            "--remove-app-state",
            "--remove-skills",
            "--remove-control-workspace",
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--codex-home",
            init_codex_home_text,
            "--yes",
        ],
        &app_home,
        &[("CODEX_HOME", init_codex_home_text)],
    );
    assert_eq!(uninstalled["status"], "ok");
    assert_eq!(uninstalled["dry_run"], false);
    assert!(!workspace.exists());
    assert!(!app_home.exists());
    assert!(!init_codex_home
        .join("skills")
        .join("codex-automation-setup")
        .exists());
    assert!(!target.join(".codex-automation").exists());
}

#[test]
fn cli_workspace_init_creates_project_boundary_inside_parent_git_repo() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let parent = temp.path().join("workspace");
    std::fs::create_dir(&parent).expect("parent workspace dir");
    std::fs::write(parent.join("README.md"), "parent workspace").expect("parent readme");
    init_git_repo(&parent);

    let control_workspace = parent.join("codex-automation-control");
    let init = run_json(
        &[
            "workspace",
            "init",
            control_workspace.to_str().expect("control workspace path"),
        ],
        &app_home,
    );

    assert_eq!(init["status"], "initialized");
    assert_eq!(init["project_boundary"]["mode"], "git_root");
    assert_eq!(
        init["project_boundary"]["previous_git_root"]
            .as_str()
            .expect("previous git root"),
        parent
            .canonicalize()
            .expect("parent canonical path")
            .to_string_lossy()
    );
    assert_eq!(
        git_output(&control_workspace, &["rev-parse", "--show-toplevel"]),
        control_workspace
            .canonicalize()
            .expect("control workspace canonical path")
            .to_string_lossy()
    );
    assert_eq!(
        git_output(&parent, &["rev-parse", "--show-toplevel"]),
        parent
            .canonicalize()
            .expect("parent canonical path")
            .to_string_lossy()
    );
}

#[test]
fn cli_target_add_generates_route2048_like_scope_registry() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation-control");
    let target = temp.path().join("route-like");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::create_dir_all(target.join("client").join("src")).expect("client src");
    std::fs::create_dir_all(
        target
            .join("container")
            .join("session-runtime")
            .join("api")
            .join("v1")
            .join("app")
            .join("src"),
    )
    .expect("session runtime src");
    std::fs::create_dir_all(target.join("container").join("main")).expect("main service");
    std::fs::create_dir_all(target.join("deploy").join("envs").join("staging"))
        .expect("deploy envs");
    std::fs::create_dir_all(target.join("tests")).expect("tests");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    std::fs::write(
        target.join("client").join("src").join("page.tsx"),
        "export {};",
    )
    .expect("client source");
    std::fs::write(target.join("tests").join("coverage-map.yaml"), "paths: []")
        .expect("coverage map");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    let added = run_json(
        &[
            "target",
            "add",
            "route-like",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    assert_eq!(added["scope_registry"]["status"], "created");
    let scopes_text =
        std::fs::read_to_string(workspace.join("targets").join("route-like.scopes.toml"))
            .expect("route-like scopes");
    assert!(scopes_text.contains("id = \"source:client-app\""));
    assert!(scopes_text.contains("id = \"source:session-runtime\""));
    assert!(scopes_text.contains("id = \"source:main-api\""));
    assert!(scopes_text.contains("id = \"ops:deploy-manifests\""));
    assert!(scopes_text.contains("id = \"tests:coverage-gate\""));

    let pack = run_json(&["target", "pack", "route-like"], &app_home);
    let scope_ids: Vec<_> = pack["pack"]["discovery_policy"]["scopes"]
        .as_array()
        .expect("route-like scopes")
        .iter()
        .map(|scope| scope["id"].as_str().expect("scope id").to_owned())
        .collect();
    assert!(scope_ids.iter().any(|id| id == "source:client-app"));
    assert!(scope_ids.iter().any(|id| id == "source:session-runtime"));
}

#[test]
fn cli_registers_target_and_records_result() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation-control");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::create_dir_all(target.join(".github").join("workflows")).expect("workflow dir");
    std::fs::create_dir_all(target.join(".runtime")).expect("runtime dir");
    std::fs::create_dir_all(target.join(".pytest_cache")).expect("pytest cache dir");
    std::fs::create_dir_all(target.join("out")).expect("out dir");
    std::fs::create_dir_all(target.join("src")).expect("src dir");
    std::fs::create_dir_all(target.join("tests")).expect("tests dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    std::fs::write(target.join("src").join("index.ts"), "export {};").expect("source");
    std::fs::write(target.join("tests").join("index.test.ts"), "export {};").expect("test source");
    std::fs::write(
        target.join(".github").join("workflows").join("ci.yml"),
        "name: ci",
    )
    .expect("workflow");
    std::fs::write(target.join(".env"), "SECRET=1").expect("env");
    std::fs::write(target.join(".DS_Store"), "hidden").expect("hidden");
    std::fs::write(target.join("out").join("bundle.js"), "generated").expect("generated");
    std::fs::write(target.join(".runtime").join("token.json"), "{}").expect("token");
    std::fs::write(target.join(".pytest_cache").join("README.md"), "cache").expect("cache");
    init_git_repo(&target);

    let db = run_json(&["db", "doctor"], &app_home);
    assert_eq!(db["status"], "ok");
    assert_eq!(db["target_count"], 0);

    let init = run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    assert_eq!(init["status"], "initialized");
    assert!(workspace.join("codex-automation.toml").is_file());
    assert!(workspace.join(".git").is_dir());
    assert_eq!(
        git_output(&workspace, &["rev-parse", "--show-toplevel"]),
        workspace
            .canonicalize()
            .expect("workspace canonical path")
            .to_string_lossy()
    );
    assert!(workspace.join("targets").is_dir());
    assert!(workspace
        .join("workers")
        .join("control-plane.toml")
        .is_file());
    assert!(workspace
        .join("workers")
        .join("repo-maintainer.toml")
        .is_file());
    assert!(workspace.join("workers").join("ops-analyst.toml").is_file());
    assert!(workspace
        .join("workers")
        .join("release-manager.toml")
        .is_file());
    assert!(workspace
        .join("workers")
        .join("security-auditor.toml")
        .is_file());
    assert!(workspace
        .join("workers")
        .join("deploy-manager.example.toml")
        .is_file());
    assert!(workspace.join("worktrees").is_dir());
    let workspace_config =
        std::fs::read_to_string(workspace.join("codex-automation.toml")).expect("workspace config");
    assert!(workspace_config.contains("[workspace_paths]"));
    assert!(workspace_config.contains("worktrees = "));
    assert!(workspace_config.contains("[app_state]"));
    assert!(workspace_config.contains("database = "));
    assert!(workspace_config.contains("logs = "));
    assert!(workspace_config.contains("artifacts = "));
    assert!(workspace_config.contains("backups = "));

    let paths = run_json(
        &[
            "paths",
            "--workspace",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    assert_eq!(paths["status"], "ok");
    assert_eq!(
        paths["app_state"]["state_root"]["path"],
        app_home.to_str().expect("app home")
    );
    assert_eq!(paths["control_workspace"]["config"]["exists"], true);

    let target_payload = run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "observe",
        ],
        &app_home,
    );
    assert_eq!(target_payload["status"], "registered");
    assert_eq!(target_payload["runtime_state_location"], "app_state");
    assert_eq!(target_payload["worktree_location"], "control_workspace");
    assert_eq!(target_payload["scope_registry"]["status"], "created");
    assert_eq!(target_payload["language_policy"]["prompt_language"], "en");
    assert_eq!(
        target_payload["language_policy"]["final_response_language"],
        "ja"
    );
    assert_eq!(
        target_payload["language_policy"]["result_summary_language"],
        "ja"
    );
    assert_eq!(target_payload["autonomy"]["profile"], "observe");
    assert_eq!(target_payload["autonomy"]["can_edit_worktree"], false);
    assert_eq!(
        target_payload["autonomy"]["can_edit_local_high_risk_paths"],
        false
    );
    assert_eq!(target_payload["autonomy"]["can_dispatch_workers"], true);
    assert_eq!(target_payload["integration"]["policy"]["auto_merge"], false);
    assert_eq!(
        target_payload["integration"]["policy"]["mode"],
        "fast_forward_only"
    );
    assert_eq!(
        target_payload["integration"]["policy"]["requires_user_confirmation"],
        true
    );
    assert!(target_payload["integration"]["questions"]
        .as_array()
        .expect("integration questions")
        .iter()
        .any(|question| question
            .as_str()
            .expect("question")
            .contains("Which branch")));
    assert!(workspace.join("targets").join("demo.toml").is_file());
    let scope_registry_path = workspace.join("targets").join("demo.scopes.toml");
    assert!(scope_registry_path.is_file());
    let scope_registry = std::fs::read_to_string(&scope_registry_path).expect("scope registry");
    assert!(scope_registry.contains("mode = \"auto_generated_editable\""));
    assert!(scope_registry.contains("[[scopes]]"));
    assert!(scope_registry.contains("id = \"repository-map\""));
    assert!(scope_registry.contains("id = \"source-code\""));
    assert!(scope_registry.contains("thread_reuse = \"per_scope\""));
    assert!(!target.join(".codex-automation").exists());
    let target_config = std::fs::read_to_string(workspace.join("targets").join("demo.toml"))
        .expect("target config");
    assert!(target_config.contains("root = "));
    assert!(target_config.contains("custom_instructions"));
    assert!(target_config.contains("logs = "));
    assert!(target_config.contains("artifacts = "));
    assert!(target_config.contains("[language_policy]"));
    assert!(target_config.contains("prompt_language = \"en\""));
    assert!(target_config.contains("final_response_language = \"ja\""));
    assert!(target_config.contains("result_summary_language = \"ja\""));
    assert!(target_config.contains("[autonomy]"));
    assert!(target_config.contains("profile_is_preset_only = true"));
    assert!(target_config.contains("can_edit_worktree = false"));
    assert!(target_config.contains("can_edit_local_high_risk_paths = false"));
    assert!(target_config.contains("[approval_policy]"));
    assert!(target_config.contains("requires_user_for_high_risk_external_side_effects = true"));
    assert!(target_config.contains("requires_user_for_deploy_push_publish = true"));
    assert!(target_config.contains("[release_policy]"));
    assert!(target_config.contains("deploy_policy = \"never\""));
    assert!(target_config.contains("[integration_policy]"));
    assert!(target_config.contains("auto_merge = false"));
    assert!(target_config.contains("requires_user_confirmation = true"));
    assert!(target_config.contains("[integration_discovery]"));
    assert!(target_config.contains("[security]"));
    assert!(target_config.contains("mode = \"auto\""));
    assert!(target_config.contains("auto_threat_model = true"));
    assert!(target_config.contains("threat_model_on_surface_change = true"));
    assert!(target_config.contains("scan_on_high_risk_findings = true"));
    assert!(target_config.contains("require_security_review_before_fix = true"));
    assert!(scope_registry.contains("security_relevant = "));
    assert!(scope_registry.contains("security_signals = "));

    let worker = run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    assert_eq!(worker["status"], "registered");
    assert_eq!(worker["worker_id"], "repo-maintainer");
    assert_eq!(worker["sandbox"], "workspace-write");
    assert!(worker["custom_instructions"]
        .as_str()
        .expect("custom instructions")
        .contains("Read the runner package working_directory first"));

    let workers = run_json(&["worker", "list", "demo"], &app_home);
    assert_eq!(workers["workers"][0]["id"], "repo-maintainer");

    let pack = run_json(&["target", "pack", "demo"], &app_home);
    assert_eq!(pack["status"], "generated");
    assert!(pack["pack"]["git"]["status"].as_str().is_some());
    assert_eq!(pack["pack"]["language_policy"]["prompt_language"], "en");
    assert_eq!(
        pack["pack"]["language_policy"]["final_response_language"],
        "ja"
    );
    assert_eq!(pack["pack"]["autonomy_policy"]["profile"], "observe");
    assert_eq!(pack["pack"]["autonomy_policy"]["can_edit_worktree"], false);
    assert_eq!(pack["pack"]["integration_policy"]["auto_merge"], false);
    assert_eq!(
        pack["pack"]["discovery_policy"]["scope_registry"]["status"],
        "loaded"
    );
    assert!(pack["pack"]["discovery_policy"]["scopes"]
        .as_array()
        .expect("scopes")
        .iter()
        .any(|scope| scope["id"] == "source-code"));
    let pack_text = std::fs::read_to_string(
        pack["pack_path"]
            .as_str()
            .expect("pack path should be present"),
    )
    .expect("target pack should exist");
    assert!(pack_text.contains("suggested_workers"));
    assert!(pack_text.contains(".github/workflows/ci.yml"));
    assert!(pack_text.contains("repo-maintainer"));
    assert!(pack_text.contains("ops-analyst"));
    let scan_files = pack["pack"]["scan"]["sample_files"]
        .as_array()
        .expect("sample files");
    assert!(!scan_files.iter().any(|value| value == ".env"));
    assert!(!scan_files.iter().any(|value| value == ".DS_Store"));
    assert!(!scan_files
        .iter()
        .any(|value| value.as_str().expect("sample file").contains(".runtime")));
    assert!(!scan_files.iter().any(|value| value
        .as_str()
        .expect("sample file")
        .contains(".pytest_cache")));
    assert!(!scan_files.iter().any(|value| value == "out/bundle.js"));

    let submitted = run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            "wo-1",
            "--status",
            "fixed",
            "--summary",
            "ok",
            "--next-action",
            "no_action",
        ],
        &app_home,
    );
    assert_eq!(submitted["status"], "recorded");
    assert_eq!(submitted["workorder_status"], "completed");

    let listed = run_json(&["result", "list", "demo"], &app_home);
    assert_eq!(listed["results"][0]["workorder_id"], "wo-1");

    let migrated = run_json(&["db", "migrate"], &app_home);
    assert_eq!(migrated["status"], "migrated");
    assert_eq!(migrated["schema_version"], 5);

    let updated = run_json(
        &[
            "update",
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--target-id",
            "demo",
        ],
        &app_home,
    );
    assert_eq!(updated["status"], "updated");
    assert_eq!(updated["mode"], "apply");
    assert_eq!(updated["database"]["status"], "migrated");
    assert_eq!(updated["database_check"]["schema_version"], 5);
    assert_eq!(updated["workspace"]["status"], "ok");
    assert_eq!(updated["targets"]["status"], "ok");
    assert_eq!(updated["target"]["status"], "ok");
    assert_eq!(updated["target_pack"]["status"], "generated");
    assert_eq!(updated["heartbeat"]["status"], "ok");
    assert_eq!(updated["heartbeat"]["dry_run"], true);
    assert_eq!(updated["runner_execution"], "not_supported");
    assert_eq!(updated["runner_handoff"], "codex_app");
    assert_eq!(
        updated["handoff"]["control_plane_thread"]["codex_app_tool"],
        "create_thread"
    );
    assert_eq!(
        updated["handoff"]["control_plane_thread"]["requires_saved_project"],
        true
    );
    assert!(updated["handoff"]["control_plane_thread"]["resume_command"]
        .as_str()
        .expect("update resume command")
        .contains("update --workspace"));
    assert!(updated["handoff"]["control_plane_thread"]["initial_prompt"]
        .as_str()
        .expect("update control-plane prompt")
        .contains("heartbeat run demo"));

    let checked = run_json(
        &[
            "update",
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--target-id",
            "demo",
            "--check",
        ],
        &app_home,
    );
    assert_eq!(checked["status"], "checked");
    assert_eq!(checked["mode"], "check");
    assert_eq!(checked["database"]["status"], "ok");
    assert!(checked["target_pack"].is_null());
    assert_eq!(checked["heartbeat"]["dry_run"], true);

    let workorder = run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "wo-2",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect target",
            "--payload-json",
            r#"{"scope":"read_only"}"#,
        ],
        &app_home,
    );
    assert_eq!(workorder["status"], "created");
    assert_eq!(workorder["workorder_status"], "queued");

    let loop_run = run_json(&["loop", "run", "demo"], &app_home);
    assert_eq!(loop_run["status"], "ready_for_worker");
    assert_eq!(loop_run["workorder_id"], "wo-2");

    let runner = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "wo-2",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(runner["status"], "handoff_ready");
    assert_eq!(runner["command"]["mode"], "handoff");
    assert_eq!(runner["command"]["runner"], "codex-app");
    assert_eq!(runner["command"]["worker"]["id"], "repo-maintainer");
    let prompt_path = runner["command"]["package"]["prompt_path"]
        .as_str()
        .expect("prompt path");
    let prompt = std::fs::read_to_string(prompt_path).expect("prompt should exist");
    assert!(prompt.contains("repo-maintainer"));
    assert!(prompt.contains("Custom Instructions"));
    assert!(prompt.contains("Keep orchestration simple"));
    assert!(prompt.contains("Follow the target repository AGENTS.md files"));
    assert!(prompt.contains("Read the runner package working_directory first"));
    assert!(prompt.contains("Working directory"));
    assert!(prompt.contains("## Language Policy"));
    assert!(prompt.contains("Use English for compact operational prompts"));
    assert!(prompt.contains("Write final user-facing reports in Japanese"));
    assert!(prompt.contains("summary in Japanese"));
    assert_eq!(runner["command"]["worktree"]["mode"], "shared_per_target");
    assert_eq!(
        runner["command"]["working_directory"],
        runner["command"]["worktree"]["path"]
    );
    let working_directory = runner["command"]["working_directory"]
        .as_str()
        .expect("working directory");
    assert_eq!(
        Path::new(working_directory),
        workspace
            .canonicalize()
            .expect("canonical workspace")
            .join("worktrees")
            .join("demo")
            .as_path()
    );
    assert!(Path::new(working_directory).join(".git").exists());
    assert!(prompt.contains("codex-automation result submit demo --workorder-id wo-2"));
    let rendered = run_json(
        &[
            "prompt",
            "render",
            "demo",
            "--workorder-id",
            "wo-2",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(rendered["status"], "rendered");
    assert!(rendered["prompt"]
        .as_str()
        .expect("rendered prompt")
        .contains("Read the runner package working_directory first"));
    assert!(rendered["prompt"]
        .as_str()
        .expect("rendered prompt")
        .contains("Write final user-facing reports in Japanese"));
    let command_path = runner["command"]["package"]["command_path"]
        .as_str()
        .expect("command path");
    let command_text = std::fs::read_to_string(command_path).expect("command should exist");
    let command_json: Value = serde_json::from_str(&command_text).expect("command json");
    assert_eq!(command_json["mode"], "handoff");
    assert_eq!(command_json["execution"], "package_only");
    assert_eq!(
        command_json["worker_thread_session"]["action"],
        "create_new_thread"
    );
    assert_eq!(
        command_json["worker_thread_session"]["reuse_policy"],
        "per_scope"
    );
    assert_eq!(command_json["worker_thread_session"]["scope"], "read_only");
    assert_eq!(
        command_json["target"]["language_policy"]["result_summary_language"],
        "ja"
    );
    assert!(command_json["binary_path"].as_str().is_some());
    assert!(command_json["result_contract"]["command"]
        .as_str()
        .expect("result command")
        .contains("result submit demo --workorder-id wo-2"));
    assert!(command_json["handoff"]["instructions"]
        .as_str()
        .expect("handoff instructions")
        .contains("Create a Codex App worker thread"));
    assert_eq!(
        command_json["codex_app_thread"]["projectId"]
            .as_str()
            .expect("worker thread project id"),
        workspace
            .canonicalize()
            .expect("canonical workspace")
            .to_string_lossy()
    );
    let handoff_path = runner["command"]["package"]["handoff_path"]
        .as_str()
        .expect("handoff path");
    let handoff_text = std::fs::read_to_string(handoff_path).expect("handoff should exist");
    assert!(handoff_text.contains("Codex Automation Handoff"));
    assert!(handoff_text.contains("control-plane thread"));
    let result_path = runner["command"]["package"]["result_path"]
        .as_str()
        .expect("result path");
    assert!(result_path.ends_with("result.json"));

    let runner_list = run_json(&["runner", "list", "demo"], &app_home);
    assert_eq!(
        runner_list["runner_runs"][0]["runner_status"],
        "handoff_ready"
    );
    assert_eq!(
        runner_list["runner_runs"][0]["worker_id"],
        "repo-maintainer"
    );
    assert_eq!(
        runner_list["runner_runs"][0]["worker_name"],
        "Repo Maintainer"
    );
    let runner_id = runner["runner_id"].as_i64().expect("runner id").to_string();
    let runner_status = run_json(&["runner", "status", "demo", &runner_id], &app_home);
    assert_eq!(
        runner_status["command"]["package"]["prompt_path"],
        prompt_path
    );
    assert_eq!(runner_status["worker_id"], "repo-maintainer");

    let marked = run_json(
        &[
            "runner",
            "mark-started",
            "demo",
            &runner_id,
            "--thread-id",
            "thread-worker-1",
        ],
        &app_home,
    );
    assert_eq!(marked["status"], "handoff_started");
    assert_eq!(marked["thread_id"], "thread-worker-1");
    let started_status = run_json(&["runner", "status", "demo", &runner_id], &app_home);
    assert_eq!(started_status["runner_status"], "handoff_started");
    assert_eq!(
        started_status["command"]["handoff"]["thread_id"],
        "thread-worker-1"
    );
    assert_eq!(
        started_status["command"]["codex_app_thread"]["thread_id"],
        "thread-worker-1"
    );
    assert_eq!(
        started_status["command"]["worker_thread_session"]["status"],
        "assigned"
    );
    assert_eq!(
        started_status["command"]["worker_thread_session"]["thread_id"],
        "thread-worker-1"
    );

    let approval = run_json(
        &[
            "approval",
            "request",
            "demo",
            "--workorder-id",
            "wo-2",
            "--approval-id",
            "approval-wo-2",
            "--reason",
            "Need operator decision",
        ],
        &app_home,
    );
    assert_eq!(approval["status"], "pending");

    let recorded = run_json(
        &[
            "approval",
            "record",
            "demo",
            "approval-wo-2",
            "--decision",
            "approved",
            "--decided-by",
            "test",
            "--message",
            "ok",
        ],
        &app_home,
    );
    assert_eq!(recorded["status"], "recorded");
    assert_eq!(recorded["decision"], "approved");

    let approvals = run_json(&["approval", "list", "demo"], &app_home);
    assert_eq!(approvals["approvals"][0]["decision"], "approved");
}

#[test]
fn cli_dispatches_security_workorders_to_security_auditor() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation-control");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "observe",
        ],
        &app_home,
    );
    let worker = run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("security-auditor.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    assert_eq!(worker["worker_id"], "security-auditor");
    assert_eq!(worker["sandbox"], "workspace-write");
    assert!(worker["skills"]
        .as_array()
        .expect("skills")
        .iter()
        .any(|skill| skill == "codex-security:threat-model"));

    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "security-1",
            "--kind",
            "security_scan",
            "--title",
            "Run security scan",
            "--payload-json",
            r#"{"scope":"auth-and-api"}"#,
        ],
        &app_home,
    );
    let ready = run_json(&["loop", "run", "demo"], &app_home);
    assert_eq!(ready["status"], "ready_for_worker");
    assert_eq!(ready["workorder_id"], "security-1");

    let runner = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "security-1",
            "--worker",
            "security-auditor",
        ],
        &app_home,
    );
    assert_eq!(runner["status"], "handoff_ready");
    assert_eq!(runner["command"]["worker"]["id"], "security-auditor");
    assert_eq!(
        runner["command"]["worker_thread_session"]["reuse_policy"],
        "per_worker"
    );
    let prompt_path = runner["command"]["package"]["prompt_path"]
        .as_str()
        .expect("prompt path");
    let prompt = std::fs::read_to_string(prompt_path).expect("prompt should exist");
    assert!(prompt.contains("codex-security:security-scan"));
    assert!(prompt.contains("security_plugin_used=true/false"));
    assert!(prompt.contains("reports/security"));
    assert!(prompt.contains("--status security_finding"));
}

#[test]
fn cli_reuses_idle_discovery_worker_thread_by_scope() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation-control");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "observe",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );

    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-1",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect target",
            "--payload-json",
            r#"{"scope":"repository-map"}"#,
        ],
        &app_home,
    );
    let first = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "scan-1",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(
        first["command"]["worker_thread_session"]["action"],
        "create_new_thread"
    );
    assert_eq!(
        first["command"]["worker_thread_session"]["scope"],
        "repository-map"
    );
    let first_runner_id = first["runner_id"]
        .as_i64()
        .expect("first runner")
        .to_string();
    run_json(
        &[
            "runner",
            "mark-started",
            "demo",
            &first_runner_id,
            "--thread-id",
            "thread-discovery-1",
        ],
        &app_home,
    );
    assert_eq!(
        run_json(&["db", "doctor"], &app_home)["worker_thread_session_count"],
        1
    );
    let submitted_first = run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            "scan-1",
            "--status",
            "discovery_no_findings",
            "--summary",
            "No issues",
            "--next-action",
            "no_action",
        ],
        &app_home,
    );
    assert_eq!(
        submitted_first["runner_completion"]["runners"][0]["status"],
        "completed_from_result"
    );
    assert_eq!(submitted_first["scope_state"]["status"], "updated");
    assert_eq!(submitted_first["scope_state"]["scope_id"], "repository-map");
    assert_eq!(submitted_first["scope_state"]["no_findings_streak"], 1);
    let scope_db = run_json(&["db", "doctor"], &app_home);
    assert_eq!(scope_db["scope_state_count"], 1);
    let target_status = run_json(&["target", "status", "demo"], &app_home);
    assert_eq!(target_status["scope_registry"]["exists"], true);
    assert_eq!(target_status["scope_state_count"], 1);
    assert_eq!(
        target_status["scope_states"][0]["scope_id"],
        "repository-map"
    );
    let first_status = run_json(&["runner", "status", "demo", &first_runner_id], &app_home);
    assert_eq!(first_status["runner_status"], "completed_from_result");
    assert_eq!(
        first_status["command"]["worker_thread_session"]["status"],
        "idle"
    );
    assert_eq!(
        first_status["command"]["worker_thread_session"]["current_runner_id"],
        Value::Null
    );
    assert_eq!(
        first_status["command"]["worker_thread_session"]["last_result_id"],
        submitted_first["result_id"]
    );

    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-2",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect same scope",
            "--payload-json",
            r#"{"scope":"repository-map"}"#,
        ],
        &app_home,
    );
    let second = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "scan-2",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(
        second["command"]["worker_thread_session"]["action"],
        "reuse_existing_thread"
    );
    assert_eq!(
        second["command"]["codex_app_thread"]["thread_id"],
        "thread-discovery-1"
    );
    let second_runner_id = second["runner_id"]
        .as_i64()
        .expect("second runner")
        .to_string();
    run_json(
        &[
            "runner",
            "mark-started",
            "demo",
            &second_runner_id,
            "--thread-id",
            "thread-discovery-1",
        ],
        &app_home,
    );
    let submitted_second = run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            "scan-2",
            "--status",
            "discovery_no_findings",
            "--summary",
            "No issues",
            "--next-action",
            "no_action",
        ],
        &app_home,
    );
    assert_eq!(
        submitted_second["runner_completion"]["runners"][0]["session"]["status"],
        "idle"
    );

    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-3",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect a different scope",
            "--payload-json",
            r#"{"scope":"api"}"#,
        ],
        &app_home,
    );
    let third = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "scan-3",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(
        third["command"]["worker_thread_session"]["action"],
        "create_new_thread"
    );
    assert!(third["command"]["codex_app_thread"]["thread_id"].is_null());
}

#[test]
fn cli_heartbeat_requeues_stale_handoff_when_target_head_changes() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation-control");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo\n").expect("readme");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-1",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect target",
            "--payload-json",
            r#"{"scope":"repository-map"}"#,
        ],
        &app_home,
    );
    let first = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "scan-1",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    let first_runner_id = first["runner_id"]
        .as_i64()
        .expect("first runner")
        .to_string();
    run_json(
        &[
            "runner",
            "mark-started",
            "demo",
            &first_runner_id,
            "--thread-id",
            "thread-discovery-1",
        ],
        &app_home,
    );
    run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            "scan-1",
            "--status",
            "discovery_no_findings",
            "--summary",
            "No issues",
            "--next-action",
            "no_action",
        ],
        &app_home,
    );

    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-2",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect same scope",
            "--payload-json",
            r#"{"scope":"repository-map"}"#,
        ],
        &app_home,
    );
    let second = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "scan-2",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(second["status"], "handoff_ready");
    assert_eq!(
        second["command"]["worker_thread_session"]["action"],
        "reuse_existing_thread"
    );
    assert_eq!(
        second["command"]["worker_thread_session"]["status"],
        "reserved"
    );
    let launch_message = second["command"]["handoff"]["launch_message"]
        .as_str()
        .expect("launch message");
    assert!(launch_message.contains("Prompt file:"));
    assert!(!launch_message.contains("# Codex Automation Worker Handoff"));
    let stale_runner_id = second["runner_id"].as_i64().expect("second runner");

    std::fs::write(target.join("README.md"), "demo\nnew canonical head\n").expect("advance target");
    git(&target, &["add", "README.md"]);
    git(&target, &["commit", "-m", "advance target"]);

    let heartbeat = run_json(
        &["heartbeat", "run", "demo", "--max-dispatches", "1"],
        &app_home,
    );
    assert_eq!(heartbeat["stale_handoffs"]["recovered_count"], 1);
    assert_eq!(
        heartbeat["stale_handoffs"]["recovered"][0]["runner_id"],
        stale_runner_id
    );
    assert_eq!(
        heartbeat["stale_handoffs"]["recovered"][0]["reason"],
        "target_head_changed"
    );
    assert_eq!(heartbeat["dispatched"][0]["status"], "handoff_ready");
    assert_ne!(heartbeat["dispatched"][0]["runner_id"], stale_runner_id);
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["worker_thread_session"]["action"],
        "reuse_existing_thread"
    );
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["worker_thread_session"]["status"],
        "reserved"
    );
    let new_launch_message = heartbeat["dispatched"][0]["command"]["handoff"]["launch_message"]
        .as_str()
        .expect("new launch message");
    assert!(new_launch_message.contains("Prompt file:"));
    assert!(!new_launch_message.contains("# Codex Automation Worker Handoff"));

    let stale_status = run_json(
        &["runner", "status", "demo", &stale_runner_id.to_string()],
        &app_home,
    );
    assert_eq!(stale_status["runner_status"], "stale_or_invalid");
    assert_eq!(
        stale_status["command"]["handoff"]["status"],
        "stale_or_invalid"
    );
    assert_eq!(
        stale_status["command"]["worker_thread_session"]["status"],
        "idle"
    );

    let runners = run_json(&["runner", "list", "demo"], &app_home);
    let stale_count = runners["runner_runs"]
        .as_array()
        .expect("runner runs")
        .iter()
        .filter(|item| item["runner_status"] == "stale_or_invalid")
        .count();
    assert_eq!(stale_count, 1);
}

#[test]
fn cli_heartbeat_marks_stale_ready_workorders_when_target_head_changes() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation-control");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo\n").expect("readme");
    init_git_repo(&target);
    let initial_head = git_output(&target, &["rev-parse", "HEAD"]);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-stale-ready",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect old head",
            "--payload-json",
            &format!(r#"{{"scope":"repository-map","target_head":"{initial_head}"}}"#),
        ],
        &app_home,
    );
    let ready = run_json(&["loop", "run", "demo"], &app_home);
    assert_eq!(ready["status"], "ready_for_worker");
    assert_eq!(ready["workorder_id"], "scan-stale-ready");

    std::fs::write(target.join("README.md"), "demo\nadvanced\n").expect("advance target");
    git(&target, &["add", "README.md"]);
    git(&target, &["commit", "-m", "advance target"]);
    let advanced_head = git_output(&target, &["rev-parse", "HEAD"]);
    assert_ne!(advanced_head, initial_head);

    let dry_run = run_json(
        &[
            "heartbeat",
            "run",
            "demo",
            "--dry-run",
            "--max-dispatches",
            "1",
        ],
        &app_home,
    );
    assert_eq!(dry_run["stale_ready_workorders"]["recovered_count"], 1);
    assert_eq!(dry_run["dispatched"][0]["status"], "skipped");
    assert_eq!(dry_run["dispatched"][0]["reason"], "stale_ready_workorder");

    let heartbeat = run_json(
        &["heartbeat", "run", "demo", "--max-dispatches", "1"],
        &app_home,
    );
    assert_eq!(heartbeat["status"], "ok");
    assert_eq!(heartbeat["stale_ready_workorders"]["recovered_count"], 1);
    assert_eq!(
        heartbeat["stale_ready_workorders"]["recovered"][0]["workorder_id"],
        "scan-stale-ready"
    );
    assert_eq!(
        heartbeat["stale_ready_workorders"]["recovered"][0]["source_head"],
        initial_head
    );
    assert_eq!(
        heartbeat["stale_ready_workorders"]["recovered"][0]["current_head"],
        advanced_head
    );
    assert_eq!(heartbeat["dispatched"][0]["status"], "handoff_ready");
    assert_ne!(
        heartbeat["dispatched"][0]["workorder_id"],
        "scan-stale-ready"
    );
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["workorder"]["payload"]["target_head"],
        advanced_head
    );
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["worktree"]["git"]["head"],
        advanced_head
    );

    let workorders = run_json(&["workorder", "list", "demo"], &app_home);
    let stale = workorders["workorders"]
        .as_array()
        .expect("workorders")
        .iter()
        .find(|item| item["id"] == "scan-stale-ready")
        .expect("stale workorder");
    assert_eq!(stale["status"], "stale_or_invalid");
}

#[test]
fn cli_dirty_balanced_target_auto_checkpoints_local_changes() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation-control");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo\n").expect("readme");
    init_git_repo(&target);
    std::fs::write(target.join("local-report.md"), "untracked report\n").expect("untracked");

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    let target_payload = run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    assert_eq!(target_payload["integration"]["git"]["dirty"], true);
    assert_eq!(
        target_payload["autonomy"]["can_edit_local_high_risk_paths"],
        true
    );
    assert_eq!(target_payload["integration"]["policy"]["auto_merge"], true);
    assert_eq!(
        target_payload["integration"]["policy"]["requires_user_confirmation"],
        false
    );
    assert_eq!(
        target_payload["integration"]["policy"]["dirty_requires_user_confirmation"],
        false
    );
    assert_eq!(
        target_payload["integration"]["policy"]["canonical_checkpoint_mode"],
        "classify_and_commit"
    );
    assert_eq!(
        target_payload["integration"]["policy"]["canonical_checkpoint_unknown_policy"],
        "commit_misc"
    );
    assert_eq!(
        target_payload["integration"]["policy"]["canonical_checkpoint_high_risk_policy"],
        "commit_separately"
    );
    assert_eq!(
        target_payload["integration"]["policy"]["push_policy"],
        "never"
    );
    let target_config =
        std::fs::read_to_string(workspace.join("targets").join("demo.toml")).expect("config");
    assert!(target_config.contains("can_edit_local_high_risk_paths = true"));
    assert!(target_config.contains("auto_merge = true"));
    assert!(target_config.contains("requires_user_confirmation = false"));
    assert!(target_config.contains("dirty_requires_user_confirmation = false"));
    assert!(target_config.contains("canonical_checkpoint_mode = \"classify_and_commit\""));
    assert!(target_config.contains("canonical_checkpoint_unknown_policy = \"commit_misc\""));
    assert!(target_config.contains("canonical_checkpoint_high_risk_policy = \"commit_separately\""));
    assert!(target_config.contains("\"alembic\""));
    assert!(target_config.contains("\"alembic/versions\""));
    assert!(target_config.contains("\"schema.sql\""));
}

#[test]
fn cli_blocks_edit_dispatch_when_autonomy_disallows_worktree_edits() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation-control");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);

    let workspace_init = run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    assert_eq!(workspace_init["status"], "initialized");

    let target_payload = run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "observe",
        ],
        &app_home,
    );
    assert_eq!(target_payload["status"], "registered");

    let worker = run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    assert_eq!(worker["worker_id"], "repo-maintainer");

    let workorder = run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "edit-1",
            "--kind",
            "maintenance_fix",
            "--title",
            "Edit policy check",
        ],
        &app_home,
    );
    assert_eq!(workorder["status"], "created");

    let dispatch_error = run_failure(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "edit-1",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert!(
        dispatch_error.contains("autonomy policy does not allow worktree edits"),
        "unexpected dispatch error: {dispatch_error}"
    );
}

#[test]
fn cli_requires_approval_for_deploy_worker_handoff() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "active",
        ],
        &app_home,
    );
    let worker = run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("deploy-manager.example.toml")
                .to_str()
                .expect("deploy worker path"),
        ],
        &app_home,
    );
    assert_eq!(worker["worker_id"], "deploy-manager");

    let workorder = run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "deploy-1",
            "--kind",
            "staging_deploy",
            "--title",
            "Deploy staging",
            "--payload-json",
            r#"{"environment":"staging","authority":{"deploy":true},"rollback":"use previous image"}"#,
        ],
        &app_home,
    );
    assert_eq!(workorder["workorder_status"], "queued");

    let error = run_failure(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "deploy-1",
            "--worker",
            "deploy-manager",
        ],
        &app_home,
    );
    assert!(error.contains("requires an approved approval before dispatch"));
    let runners = run_json(&["runner", "list", "demo"], &app_home);
    assert!(runners["runner_runs"]
        .as_array()
        .expect("runner runs")
        .is_empty());

    let approval = run_json(
        &[
            "approval",
            "request",
            "demo",
            "--workorder-id",
            "deploy-1",
            "--approval-id",
            "approval-deploy-1",
            "--reason",
            "Approve staging deploy",
        ],
        &app_home,
    );
    assert_eq!(approval["status"], "pending");

    run_json(
        &[
            "approval",
            "record",
            "demo",
            "approval-deploy-1",
            "--decision",
            "approved",
            "--decided-by",
            "test",
            "--message",
            "staging deploy approved",
        ],
        &app_home,
    );

    let runner = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "deploy-1",
            "--worker",
            "deploy-manager",
        ],
        &app_home,
    );
    assert_eq!(runner["status"], "handoff_ready");
    assert_eq!(runner["command"]["worker"]["id"], "deploy-manager");
    assert_eq!(runner["command"]["approval_gate"]["status"], "approved");
    assert_eq!(
        runner["command"]["approval_gate"]["approval"]["approval_id"],
        "approval-deploy-1"
    );
    let prompt_path = runner["command"]["package"]["prompt_path"]
        .as_str()
        .expect("prompt path");
    let prompt = std::fs::read_to_string(prompt_path).expect("prompt should exist");
    assert!(prompt.contains("Approval Gate"));
    assert!(prompt.contains("approval-deploy-1"));
    assert!(prompt.contains("staging_deploy"));
}

#[test]
fn cli_dispatch_surfaces_high_risk_context_without_blocking_autonomous_fix() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::create_dir_all(target.join("container").join("payments")).expect("payments dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    std::fs::write(
        target.join("container").join("payments").join("service.py"),
        "print('payments')\n",
    )
    .expect("payments source");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "fix-payments",
            "--kind",
            "maintenance_fix",
            "--title",
            "Fix payments race",
            "--payload-json",
            r#"{"mode":"worktree_fix","source_result":{"summary":"Fix container/payments/api/v1/app/src/services/shop/service.py reservation race","payload":{"scope_definition":{"risk":"high","paths":["container/payments/**"]}}}}"#,
        ],
        &app_home,
    );

    let runner = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "fix-payments",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(runner["status"], "handoff_ready");
    let gate = &runner["command"]["approval_gate"];
    assert_eq!(gate["required"], false);
    assert_eq!(gate["status"], "autonomous_high_risk_context");
    assert_eq!(gate["risk_context"]["has_high_risk_context"], true);
    assert!(gate["risk_context"]["terms"]
        .as_array()
        .expect("risk terms")
        .iter()
        .any(|term| term.as_str() == Some("payments")));
    assert!(gate["risk_context"]["high_risk_paths"]
        .as_array()
        .expect("high risk paths")
        .iter()
        .any(|path| path.as_str() == Some("container/payments/**")));
    let prompt = std::fs::read_to_string(
        runner["command"]["package"]["prompt_path"]
            .as_str()
            .expect("prompt path"),
    )
    .expect("prompt");
    assert!(prompt.contains("autonomous_high_risk_context"));
    assert!(prompt.contains("container/payments"));
    assert!(prompt.contains("can_edit_local_high_risk_paths=true"));
    assert!(prompt.contains("High-risk path matches are context labels"));
    assert!(prompt.contains("provider-state mutation"));
}

#[test]
fn cli_heartbeat_generates_pack_and_dispatches_ready_work() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("Cargo.toml"), "[package]\nname = \"demo\"\n").expect("marker");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "observe",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );

    let heartbeat = run_json(&["heartbeat", "run", "demo"], &app_home);
    assert_eq!(heartbeat["status"], "ok");
    assert_eq!(heartbeat["dispatch_summary"]["status"], "dispatched");
    assert_eq!(heartbeat["dispatch_summary"]["dispatched_count"], 6);
    let dispatched = heartbeat["dispatched"].as_array().expect("dispatched");
    assert_eq!(dispatched.len(), 6);
    for package in dispatched {
        assert_eq!(package["status"], "handoff_ready");
        assert_eq!(package["command"]["worker"]["id"], "repo-maintainer");
        assert_eq!(
            package["command"]["workorder"]["payload"]["scope_definition"]["thread_reuse"],
            "per_scope"
        );
        assert!(
            package["command"]["workorder"]["payload"]["scope_registry_path"]
                .as_str()
                .expect("scope registry path")
                .ends_with("demo.scopes.toml")
        );
    }
    assert_eq!(
        dispatched[0]["command"]["workorder"]["payload"]["scope"],
        "repository-map"
    );
    assert_eq!(
        dispatched[1]["command"]["workorder"]["payload"]["scope"],
        "source-code"
    );
    let heartbeat_working_directory = heartbeat["dispatched"][0]["command"]["working_directory"]
        .as_str()
        .expect("heartbeat working directory");
    assert_eq!(
        Path::new(heartbeat_working_directory),
        workspace
            .canonicalize()
            .expect("canonical workspace")
            .join("worktrees")
            .join("demo")
            .as_path()
    );
    assert!(Path::new(heartbeat_working_directory).join(".git").exists());
    assert!(std::fs::read_to_string(
        heartbeat["target_pack"]["pack_path"]
            .as_str()
            .expect("pack path")
    )
    .expect("target pack")
    .contains("Cargo.toml"));

    let idle_heartbeat = run_json(&["heartbeat", "run", "demo"], &app_home);
    assert_eq!(idle_heartbeat["status"], "ok");
    assert_eq!(
        idle_heartbeat["dispatch_summary"]["status"],
        "handoff_pending"
    );
    assert_eq!(
        idle_heartbeat["dispatch_summary"]["reason"],
        "worker_thread_launch_pending"
    );
    assert_eq!(
        idle_heartbeat["dispatch_summary"]["handoff"]["runner_id"],
        heartbeat["dispatched"][0]["runner_id"]
    );
    assert_eq!(
        idle_heartbeat["dispatch_summary"]["handoff"]["package"]["prompt_path"],
        heartbeat["dispatched"][0]["command"]["package"]["prompt_path"]
    );
    assert_eq!(idle_heartbeat["dispatch_summary"]["dispatched_count"], 0);
}

#[test]
fn cli_heartbeat_skips_quiet_discovery_scopes_at_current_head() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("Cargo.toml"), "[package]\nname = \"demo\"\n").expect("marker");
    init_git_repo(&target);
    let initial_head = git_output(&target, &["rev-parse", "HEAD"]);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "observe",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );

    let first = run_json(&["heartbeat", "run", "demo"], &app_home);
    assert_eq!(first["dispatch_summary"]["status"], "dispatched");
    assert_eq!(first["dispatch_summary"]["dispatched_count"], 6);
    let dispatched = first["dispatched"].as_array().expect("dispatched");
    for package in dispatched {
        let workorder_id = package["workorder_id"].as_str().expect("workorder id");
        assert_eq!(
            package["command"]["workorder"]["payload"]["target_head"],
            initial_head
        );
        run_json(
            &[
                "result",
                "submit",
                "demo",
                "--workorder-id",
                workorder_id,
                "--status",
                "discovery_no_findings",
                "--summary",
                "No findings",
                "--next-action",
                "no_action",
            ],
            &app_home,
        );
    }

    let quiet = run_json(&["heartbeat", "run", "demo"], &app_home);
    assert_eq!(quiet["status"], "ok");
    assert_eq!(quiet["dispatch_summary"]["status"], "idle");
    assert_eq!(quiet["dispatch_summary"]["dispatched_count"], 0);
    assert_eq!(
        quiet["dispatch_summary"]["active_workorder"]["status"],
        "no_discovery_scope_available"
    );
    let skipped = quiet["dispatch_summary"]["active_workorder"]["selection"]["skipped_scopes"]
        .as_array()
        .expect("skipped scopes");
    assert_eq!(skipped.len(), 6);
    assert!(skipped
        .iter()
        .all(|scope| scope["reason"] == "quiet_at_current_head"));
    assert!(skipped
        .iter()
        .all(|scope| scope["current_head"] == initial_head));
    let workorders = run_json(&["workorder", "list", "demo"], &app_home);
    assert_eq!(
        workorders["workorders"]
            .as_array()
            .expect("workorders")
            .len(),
        6
    );

    std::fs::write(
        target.join("Cargo.toml"),
        "[package]\nname = \"demo\"\nversion = \"0.1.0\"\n",
    )
    .expect("advance marker");
    git(&target, &["add", "Cargo.toml"]);
    git(&target, &["commit", "-m", "advance target head"]);
    let advanced_head = git_output(&target, &["rev-parse", "HEAD"]);
    assert_ne!(advanced_head, initial_head);

    let after_head_change = run_json(&["heartbeat", "run", "demo"], &app_home);
    assert_eq!(
        after_head_change["dispatch_summary"]["status"],
        "dispatched"
    );
    assert_eq!(
        after_head_change["dispatched"][0]["command"]["workorder"]["payload"]["target_head"],
        advanced_head
    );
}

#[test]
fn cli_heartbeat_creates_followup_workorder_from_result_next_action() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);
    let scanned_head = git_output(&target, &["rev-parse", "HEAD"]);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-1",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect target",
            "--payload-json",
            &format!(r#"{{"scope":"read_only","target_head":"{scanned_head}"}}"#),
        ],
        &app_home,
    );
    let runner = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "scan-1",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(runner["status"], "handoff_ready");

    let result = run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            "scan-1",
            "--status",
            "discovery_findings",
            "--summary",
            "README needs a small cleanup",
            "--next-action",
            "create_followup_workorder",
        ],
        &app_home,
    );
    assert_eq!(result["result_id"], 1);

    let heartbeat = run_json(&["heartbeat", "run", "demo"], &app_home);
    assert_eq!(heartbeat["status"], "ok");
    assert_eq!(
        heartbeat["followups"]["candidate_source"],
        "latest_scope_states_and_validated_results"
    );
    assert_eq!(heartbeat["followups"]["created_count"], 1);
    assert_eq!(
        heartbeat["followups"]["followups"][0]["workorder"]["kind"],
        "maintenance_fix"
    );
    assert_eq!(
        heartbeat["actions"][0]["result"]["workorder_id"],
        "followup-scan-1-1"
    );
    assert_eq!(
        heartbeat["actions"][0]["result"]["status"],
        "ready_for_worker"
    );
    assert_eq!(heartbeat["dispatch_summary"]["status"], "dispatched");
    assert_eq!(
        heartbeat["dispatched"][0]["workorder_id"],
        "followup-scan-1-1"
    );
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["worker"]["id"],
        "repo-maintainer"
    );
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["workorder"]["kind"],
        "maintenance_fix"
    );
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["workorder"]["payload"]["source_head"],
        scanned_head
    );
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["workorder"]["payload"]["current_head"],
        scanned_head
    );

    let second = run_json(&["heartbeat", "run", "demo"], &app_home);
    assert_eq!(second["followups"]["created_count"], 0);
    assert_eq!(second["followups"]["skipped_count"], 1);
    assert_eq!(
        second["followups"]["followups"][0]["reason"],
        "followup_exists"
    );
    let workorders = run_json(&["workorder", "list", "demo"], &app_home);
    let items = workorders["workorders"].as_array().expect("workorders");
    let followup_count = items
        .iter()
        .filter(|workorder| {
            workorder["id"]
                .as_str()
                .expect("workorder id")
                .starts_with("followup-scan-1-1")
        })
        .count();
    assert_eq!(followup_count, 1);
}

#[test]
fn cli_heartbeat_escalates_security_sensitive_discovery_to_security_auditor() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir_all(target.join("container").join("auth")).expect("auth dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    std::fs::write(
        target.join("container").join("auth").join("handler.py"),
        "def check_token():\n    return True\n",
    )
    .expect("auth source");
    init_git_repo(&target);
    let scanned_head = git_output(&target, &["rev-parse", "HEAD"]);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("repo-maintainer worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("security-auditor.toml")
                .to_str()
                .expect("security-auditor worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-auth",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect auth",
            "--payload-json",
            &format!(r#"{{"scope":"source:auth","target_head":"{scanned_head}"}}"#),
        ],
        &app_home,
    );
    run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "scan-auth",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            "scan-auth",
            "--status",
            "discovery_findings",
            "--summary",
            "Auth token handling in container/auth/handler.py may allow admin access without a permission check",
            "--next-action",
            "create_followup_workorder",
        ],
        &app_home,
    );

    let heartbeat = run_json(&["heartbeat", "run", "demo"], &app_home);
    assert_eq!(heartbeat["status"], "ok");
    assert_eq!(heartbeat["followups"]["created_count"], 1);
    let followup = &heartbeat["followups"]["followups"][0];
    assert_eq!(followup["workorder"]["kind"], "security_review");
    assert_eq!(
        followup["workorder"]["title"],
        "Review discovery finding with Codex Security"
    );

    assert_eq!(heartbeat["dispatch_summary"]["status"], "dispatched");
    assert_eq!(
        heartbeat["dispatched"][0]["workorder_id"],
        "followup-scan-auth-1"
    );
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["worker"]["id"],
        "security-auditor"
    );
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["workorder"]["kind"],
        "security_review"
    );
    let dispatched_payload = &heartbeat["dispatched"][0]["command"]["workorder"]["payload"];
    assert_eq!(dispatched_payload["mode"], "security_review");
    assert_eq!(dispatched_payload["read_only"], true);
    assert_eq!(dispatched_payload["preferred_worker"], "security-auditor");
    assert!(dispatched_payload["security_escalation"]["matched_terms"]
        .as_array()
        .expect("matched terms")
        .iter()
        .any(|term| term.as_str() == Some("auth")));
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["workorder"]["payload"]["source_head"],
        scanned_head
    );
    let prompt = std::fs::read_to_string(
        heartbeat["dispatched"][0]["command"]["package"]["prompt_path"]
            .as_str()
            .expect("prompt path"),
    )
    .expect("prompt");
    assert!(prompt.contains("## Security Policy"));
    assert!(prompt.contains("codex-security:security-scan"));
    assert!(prompt.contains("--status security_finding"));
    assert!(prompt.contains("security_plugin_used=true/false"));
}

#[test]
fn cli_heartbeat_promotes_validated_security_finding_to_prioritized_fix() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir_all(target.join("container").join("runtime")).expect("runtime dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    std::fs::write(
        target
            .join("container")
            .join("runtime")
            .join("workspace_scope.py"),
        "def allowed_root(path):\n    return path\n",
    )
    .expect("runtime source");
    init_git_repo(&target);
    let scanned_head = git_output(&target, &["rev-parse", "HEAD"]);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("repo-maintainer worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("security-auditor.toml")
                .to_str()
                .expect("security-auditor worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-runtime",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect runtime",
            "--payload-json",
            &format!(r#"{{"scope":"source:runtime","target_head":"{scanned_head}"}}"#),
        ],
        &app_home,
    );
    run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "scan-runtime",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            "scan-runtime",
            "--status",
            "discovery_findings",
            "--summary",
            "container/runtime/workspace_scope.py accepts a shared runtime root; security review recommended",
            "--next-action",
            "create_followup_workorder",
        ],
        &app_home,
    );

    let security_review = run_json(&["heartbeat", "run", "demo"], &app_home);
    assert_eq!(security_review["status"], "ok");
    assert_eq!(
        security_review["followups"]["followups"][0]["workorder"]["kind"],
        "security_review"
    );
    let security_workorder_id = security_review["dispatched"][0]["workorder_id"]
        .as_str()
        .expect("security workorder id")
        .to_owned();

    let security_result = run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            &security_workorder_id,
            "--status",
            "security_finding",
            "--summary",
            "security_plugin_used=true; Severity=Medium/P2; reviewed_head matches current HEAD; fix workspace root validation",
            "--next-action",
            "create_followup_workorder",
        ],
        &app_home,
    );
    assert_eq!(security_result["result_status"], "security_finding");

    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "background-discovery",
            "--kind",
            "repo_discovery",
            "--title",
            "Background discovery",
            "--payload-json",
            &format!(r#"{{"scope":"repository-map","target_head":"{scanned_head}"}}"#),
        ],
        &app_home,
    );

    let promoted = run_json(
        &["heartbeat", "run", "demo", "--max-dispatches", "1"],
        &app_home,
    );
    assert_eq!(promoted["status"], "ok");
    assert_eq!(
        promoted["followups"]["candidate_source"],
        "latest_scope_states_and_validated_results"
    );
    assert_eq!(promoted["followups"]["created_count"], 1);
    let followup = promoted["followups"]["followups"]
        .as_array()
        .expect("followups")
        .iter()
        .find(|item| item["status"] == "created")
        .expect("created followup");
    assert_eq!(followup["workorder"]["kind"], "maintenance_fix");
    assert_eq!(
        followup["workorder"]["title"],
        "Follow up on security finding"
    );
    let dispatched_workorder = &promoted["dispatched"][0]["command"]["workorder"];
    assert_eq!(
        dispatched_workorder["payload"]["source_status"],
        "security_finding"
    );
    assert_eq!(
        dispatched_workorder["payload"]["validated_finding"]["promotion"],
        "validated_finding_to_fix"
    );
    assert_eq!(
        dispatched_workorder["payload"]["validated_finding"]["source"],
        "validated_result"
    );
    assert_eq!(
        promoted["dispatched"][0]["workorder_id"],
        followup["workorder"]["workorder_id"]
    );
    assert_eq!(
        promoted["dispatched"][0]["command"]["worker"]["id"],
        "repo-maintainer"
    );
    assert_eq!(
        promoted["dispatched"][0]["command"]["workorder"]["kind"],
        "maintenance_fix"
    );

    let workorders = run_json(&["workorder", "list", "demo"], &app_home);
    let background = workorders["workorders"]
        .as_array()
        .expect("workorders")
        .iter()
        .find(|workorder| workorder["id"] == "background-discovery")
        .expect("background discovery");
    assert_eq!(background["status"], "ready_for_worker");
}

#[test]
fn cli_heartbeat_creates_threat_model_from_security_surfaces() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir_all(target.join("src").join("api")).expect("api dir");
    std::fs::write(
        target.join("src").join("api").join("webhook.ts"),
        "export function postWebhook() { return Response.json({ ok: true }); }\n",
    )
    .expect("api source");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    let scope_registry =
        std::fs::read_to_string(workspace.join("targets").join("demo.scopes.toml"))
            .expect("scope registry");
    assert!(scope_registry.contains("id = \"source:entrypoints\""));
    assert!(scope_registry.contains("security_relevant = true"));
    assert!(scope_registry.contains("external_entrypoint"));

    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("security-auditor.toml")
                .to_str()
                .expect("security-auditor worker path"),
        ],
        &app_home,
    );

    let heartbeat = run_json(
        &["heartbeat", "run", "demo", "--max-dispatches", "1"],
        &app_home,
    );
    assert_eq!(heartbeat["status"], "ok");
    assert_eq!(heartbeat["threat_model"]["status"], "created");
    assert_eq!(
        heartbeat["threat_model"]["workorder"]["kind"],
        "threat_model"
    );
    assert_eq!(heartbeat["dispatch_summary"]["status"], "dispatched");
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["worker"]["id"],
        "security-auditor"
    );
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["workorder"]["kind"],
        "threat_model"
    );
    let payload = &heartbeat["dispatched"][0]["command"]["workorder"]["payload"];
    assert_eq!(payload["mode"], "threat_model");
    assert_eq!(payload["read_only"], true);
    assert_eq!(payload["preferred_worker"], "security-auditor");
    let surface_hash = payload["security_surface_hash"]
        .as_str()
        .expect("security surface hash")
        .to_owned();
    let surfaces = payload["security_surface_model"]["surfaces"]
        .as_array()
        .expect("security surfaces");
    assert!(surfaces.iter().any(|surface| {
        surface["scope_id"] == "source:entrypoints"
            && surface["signals"]
                .as_array()
                .expect("signals")
                .iter()
                .any(|signal| signal.as_str() == Some("external_entrypoint"))
    }));

    let prompt = std::fs::read_to_string(
        heartbeat["dispatched"][0]["command"]["package"]["prompt_path"]
            .as_str()
            .expect("prompt path"),
    )
    .expect("prompt");
    assert!(prompt.contains("## Security Policy"));
    assert!(prompt.contains("security_surface_hash"));
    assert!(prompt.contains("--status threat_model"));

    let workorder_id = heartbeat["dispatched"][0]["workorder_id"]
        .as_str()
        .expect("workorder id");
    let result = run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            workorder_id,
            "--status",
            "threat_model",
            "--summary",
            "Threat model created with security_plugin_used=false",
            "--next-action",
            "no_action",
        ],
        &app_home,
    );
    assert_eq!(result["status"], "recorded");
    assert_eq!(result["workorder_status"], "completed");

    let completed_workorder = run_json(&["workorder", "status", "demo", workorder_id], &app_home);
    assert_eq!(completed_workorder["status"], "ok");
    assert_eq!(
        completed_workorder["payload"]["security_surface_hash"],
        surface_hash
    );

    let rerun = run_json(&["heartbeat", "run", "demo", "--dry-run"], &app_home);
    assert_eq!(rerun["status"], "ok");
    assert_eq!(rerun["threat_model"]["status"], "skipped");
    assert_eq!(rerun["threat_model"]["reason"], "threat_model_current");
    assert_eq!(
        rerun["threat_model"]["existing_workorder"]["payload"]["security_surface_hash"],
        surface_hash
    );
}

#[test]
fn cli_heartbeat_skips_unversioned_discovery_followup() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-unversioned",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect target without head",
            "--payload-json",
            r#"{"scope":"repository-map"}"#,
        ],
        &app_home,
    );
    let result = run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            "scan-unversioned",
            "--status",
            "discovery_findings",
            "--summary",
            "README needs a small cleanup",
            "--next-action",
            "create_followup_workorder",
        ],
        &app_home,
    );
    assert_eq!(result["result_id"], 1);

    let heartbeat = run_json(&["heartbeat", "run", "demo"], &app_home);
    assert_eq!(heartbeat["status"], "ok");
    assert_eq!(heartbeat["followups"]["created_count"], 0);
    assert_eq!(heartbeat["followups"]["skipped_count"], 1);
    assert_eq!(
        heartbeat["followups"]["followups"][0]["reason"],
        "unversioned_source_head"
    );
    assert_eq!(
        heartbeat["followups"]["followups"][0]["recommended_action"],
        "rerun_discovery_before_followup"
    );

    let workorders = run_json(&["workorder", "list", "demo"], &app_home);
    let workorders = workorders["workorders"]
        .as_array()
        .expect("workorders should be an array");
    assert!(workorders
        .iter()
        .all(|item| item["id"] != "followup-scan-unversioned-1"));
}

#[test]
fn cli_heartbeat_uses_latest_scope_result_for_followups() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);
    let scanned_head = git_output(&target, &["rev-parse", "HEAD"]);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    for (id, summary) in [
        ("scan-old", "old README issue"),
        ("scan-latest", "latest README issue"),
    ] {
        run_json(
            &[
                "workorder",
                "create",
                "demo",
                "--id",
                id,
                "--kind",
                "repo_discovery",
                "--title",
                "Inspect target",
                "--payload-json",
                &format!(r#"{{"scope":"repository-map","target_head":"{scanned_head}"}}"#),
            ],
            &app_home,
        );
        run_json(
            &[
                "result",
                "submit",
                "demo",
                "--workorder-id",
                id,
                "--status",
                "discovery_findings",
                "--summary",
                summary,
                "--next-action",
                "create_followup_workorder",
            ],
            &app_home,
        );
    }

    let heartbeat = run_json(&["heartbeat", "run", "demo", "--dry-run"], &app_home);
    assert_eq!(heartbeat["status"], "ok");
    assert_eq!(heartbeat["followups"]["planned_count"], 1);
    assert_eq!(heartbeat["followups"]["skipped_count"], 0);
    assert_eq!(
        heartbeat["followups"]["followups"][0]["source_workorder_id"],
        "scan-latest"
    );
    assert_eq!(
        heartbeat["followups"]["followups"][0]["workorder_id"],
        "followup-scan-latest-2"
    );
    assert_eq!(
        heartbeat["followups"]["followups"][0]["payload"]["source_result"]["candidate_source"],
        "latest_scope_state"
    );

    let workorders = run_json(&["workorder", "list", "demo"], &app_home);
    let workorders = workorders["workorders"]
        .as_array()
        .expect("workorders should be an array");
    assert!(workorders
        .iter()
        .all(|item| item["id"] != "followup-scan-old-1"));
}

#[test]
fn cli_heartbeat_skips_followup_when_discovery_head_is_stale() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);
    let scanned_head = git_output(&target, &["rev-parse", "HEAD"]);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    let payload =
        format!(r#"{{"scope":"repository-map","target_head":"{scanned_head}","read_only":true}}"#);
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-stale",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect target",
            "--payload-json",
            &payload,
        ],
        &app_home,
    );
    let result = run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            "scan-stale",
            "--status",
            "discovery_findings",
            "--summary",
            "README needs a small cleanup",
            "--next-action",
            "create_followup_workorder",
        ],
        &app_home,
    );
    assert_eq!(result["result_id"], 1);

    std::fs::write(target.join("README.md"), "demo\nnew line\n").expect("update readme");
    git(&target, &["add", "README.md"]);
    git(&target, &["commit", "-m", "advance target"]);
    let current_head = git_output(&target, &["rev-parse", "HEAD"]);
    assert_ne!(scanned_head, current_head);

    let heartbeat = run_json(&["heartbeat", "run", "demo"], &app_home);
    assert_eq!(heartbeat["status"], "ok");
    assert_eq!(heartbeat["followups"]["created_count"], 0);
    assert_eq!(heartbeat["followups"]["skipped_count"], 1);
    assert_eq!(
        heartbeat["followups"]["followups"][0]["reason"],
        "stale_source_head"
    );
    assert_eq!(
        heartbeat["followups"]["followups"][0]["source_head"],
        scanned_head
    );
    assert_eq!(
        heartbeat["followups"]["followups"][0]["current_head"],
        current_head
    );

    let workorders = run_json(&["workorder", "list", "demo"], &app_home);
    let workorders = workorders["workorders"]
        .as_array()
        .expect("workorders should be an array");
    assert!(workorders
        .iter()
        .all(|item| item["id"] != "followup-scan-stale-1"));
}

#[test]
fn cli_heartbeat_uses_runner_head_for_discovery_followup_staleness() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);
    let queued_head = git_output(&target, &["rev-parse", "HEAD"]);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-after-advance",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect target",
            "--payload-json",
            &format!(r#"{{"scope":"repository-map","target_head":"{queued_head}"}}"#),
        ],
        &app_home,
    );

    std::fs::write(target.join("README.md"), "demo\nnew current line\n").expect("update readme");
    git(&target, &["add", "README.md"]);
    git(&target, &["commit", "-m", "advance target before dispatch"]);
    let dispatched_head = git_output(&target, &["rev-parse", "HEAD"]);
    assert_ne!(queued_head, dispatched_head);

    let runner = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "scan-after-advance",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(runner["status"], "handoff_ready");
    assert_eq!(
        runner["command"]["workorder"]["payload"]["target_head"],
        queued_head
    );
    assert_eq!(
        runner["command"]["worktree"]["git"]["head"],
        dispatched_head
    );

    run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            "scan-after-advance",
            "--status",
            "discovery_findings",
            "--summary",
            "README needs a follow-up based on the dispatched worktree head",
            "--next-action",
            "create_followup_workorder",
        ],
        &app_home,
    );

    let heartbeat = run_json(&["heartbeat", "run", "demo", "--dry-run"], &app_home);
    assert_eq!(heartbeat["status"], "ok");
    assert_eq!(heartbeat["followups"]["planned_count"], 1);
    assert_eq!(heartbeat["followups"]["skipped_count"], 0);
    assert_eq!(
        heartbeat["followups"]["followups"][0]["workorder_id"],
        "followup-scan-after-advance-1"
    );
    assert_eq!(
        heartbeat["followups"]["followups"][0]["payload"]["source_head"],
        dispatched_head
    );
    assert_eq!(
        heartbeat["followups"]["followups"][0]["payload"]["current_head"],
        dispatched_head
    );
    assert_eq!(
        heartbeat["followups"]["followups"][0]["payload"]["source_result"]["reviewed_head"],
        dispatched_head
    );
    assert_eq!(
        heartbeat["followups"]["followups"][0]["payload"]["source_result"]["source_scan"]
            ["last_scan_head"],
        queued_head
    );
}

#[test]
fn cli_heartbeat_dispatches_maintenance_to_repo_maintainer_not_control_plane() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    let control_plane = run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("control-plane.toml")
                .to_str()
                .expect("control-plane worker path"),
        ],
        &app_home,
    );
    assert_eq!(control_plane["worker_id"], "control-plane");
    assert_eq!(control_plane["allowed_workorder_kinds"][0], "control_plane");
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("repo-maintainer worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "fix-1",
            "--kind",
            "maintenance_fix",
            "--title",
            "Clean generated artifacts",
            "--payload-json",
            r#"{"mode":"worktree_fix"}"#,
        ],
        &app_home,
    );

    let heartbeat = run_json(
        &["heartbeat", "run", "demo", "--max-dispatches", "1"],
        &app_home,
    );
    assert_eq!(heartbeat["dispatch_summary"]["status"], "dispatched");
    assert_eq!(heartbeat["dispatched"][0]["workorder_id"], "fix-1");
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["worker"]["id"],
        "repo-maintainer"
    );
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["workorder"]["kind"],
        "maintenance_fix"
    );
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["worktree"]["mode"],
        "per_runner"
    );
    let working_directory = heartbeat["dispatched"][0]["command"]["working_directory"]
        .as_str()
        .expect("working directory");
    assert!(working_directory.contains("demo-runners"));
    assert!(Path::new(working_directory).join(".git").exists());
    let prompt_path = heartbeat["dispatched"][0]["command"]["package"]["prompt_path"]
        .as_str()
        .expect("prompt path");
    let prompt = std::fs::read_to_string(prompt_path).expect("prompt");
    assert!(prompt.contains("--status fixed"));
    assert!(!prompt.contains("--status discovery_no_findings"));
}

#[test]
fn cli_heartbeat_dispatches_multiple_edit_workorders_to_isolated_worktrees() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("repo-maintainer worker path"),
        ],
        &app_home,
    );
    for id in ["fix-a", "fix-b"] {
        run_json(
            &[
                "workorder",
                "create",
                "demo",
                "--id",
                id,
                "--kind",
                "maintenance_fix",
                "--title",
                "Update readme",
                "--payload-json",
                r#"{"scope":"README.md"}"#,
            ],
            &app_home,
        );
    }

    let heartbeat = run_json(
        &["heartbeat", "run", "demo", "--max-dispatches", "2"],
        &app_home,
    );
    assert_eq!(heartbeat["status"], "ok");
    assert_eq!(heartbeat["dispatch_summary"]["status"], "dispatched");
    assert_eq!(heartbeat["dispatch_summary"]["dispatched_count"], 2);
    let dispatched = heartbeat["dispatched"].as_array().expect("dispatched");
    assert_eq!(dispatched.len(), 2);

    let first_dir = dispatched[0]["command"]["working_directory"]
        .as_str()
        .expect("first working directory");
    let second_dir = dispatched[1]["command"]["working_directory"]
        .as_str()
        .expect("second working directory");
    assert_ne!(first_dir, second_dir);
    let shared_worktree = workspace
        .canonicalize()
        .expect("canonical workspace")
        .join("worktrees")
        .join("demo");

    for package in dispatched {
        assert_eq!(package["status"], "handoff_ready");
        assert_eq!(package["command"]["worker"]["id"], "repo-maintainer");
        assert_eq!(package["command"]["workorder"]["kind"], "maintenance_fix");
        assert_eq!(package["command"]["worktree"]["mode"], "per_runner");
        assert!(package["command"]["working_directory"]
            .as_str()
            .expect("working directory")
            .contains("demo-runners"));
        assert_eq!(
            package["command"]["target"]["shared_worktree_path"],
            shared_worktree.to_str().expect("shared worktree path")
        );
        assert_eq!(
            package["command"]["target"]["worktree_path"],
            package["command"]["working_directory"]
        );
        assert!(Path::new(
            package["command"]["working_directory"]
                .as_str()
                .expect("working directory")
        )
        .join(".git")
        .exists());
    }

    let workorders = run_json(&["workorder", "list", "demo"], &app_home);
    let statuses: Vec<_> = workorders["workorders"]
        .as_array()
        .expect("workorders")
        .iter()
        .map(|workorder| {
            (
                workorder["id"].as_str().expect("workorder id"),
                workorder["status"].as_str().expect("workorder status"),
            )
        })
        .collect();
    assert!(statuses.contains(&("fix-a", "handoff_ready")));
    assert!(statuses.contains(&("fix-b", "handoff_ready")));
}

#[test]
fn cli_heartbeat_skips_needs_user_and_dispatches_next_safe_workorder() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("repo-maintainer worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "needs-operator",
            "--kind",
            "maintenance_fix",
            "--title",
            "Needs operator decision",
            "--payload-json",
            r#"{"mode":"worktree_fix","risk":"operator_decision"}"#,
        ],
        &app_home,
    );
    let approval = run_json(
        &[
            "approval",
            "request",
            "demo",
            "--workorder-id",
            "needs-operator",
            "--reason",
            "Operator must approve this cleanup",
        ],
        &app_home,
    );
    assert_eq!(approval["status"], "pending");
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "safe-followup",
            "--kind",
            "maintenance_fix",
            "--title",
            "Safe follow-up",
            "--payload-json",
            r#"{"mode":"worktree_fix","scope":"safe"}"#,
        ],
        &app_home,
    );

    let heartbeat = run_json(
        &["heartbeat", "run", "demo", "--max-dispatches", "1"],
        &app_home,
    );
    assert_eq!(heartbeat["status"], "ok");
    assert_eq!(
        heartbeat["actions"][0]["result"]["status"],
        "ready_for_worker"
    );
    assert_eq!(
        heartbeat["actions"][0]["result"]["workorder_id"],
        "safe-followup"
    );
    assert_eq!(heartbeat["dispatch_summary"]["status"], "dispatched");
    assert_eq!(heartbeat["dispatch_summary"]["dispatched_count"], 1);
    assert_eq!(heartbeat["dispatched"][0]["workorder_id"], "safe-followup");

    let workorders = run_json(&["workorder", "list", "demo"], &app_home);
    let items = workorders["workorders"].as_array().expect("workorders");
    let needs_user = items
        .iter()
        .find(|item| item["id"] == "needs-operator")
        .expect("needs user workorder");
    assert_eq!(needs_user["status"], "needs_user");
    let safe = items
        .iter()
        .find(|item| item["id"] == "safe-followup")
        .expect("safe workorder");
    assert_eq!(safe["status"], "handoff_ready");
}

#[test]
fn cli_heartbeat_integrates_completed_worktree_on_configured_branch() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo\n").expect("readme");
    std::fs::write(target.join("NOTES.md"), "initial note\n").expect("notes");
    init_git_repo(&target);
    git(&target, &["branch", "-M", "trunk"]);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    let target_config_path = workspace.join("targets").join("demo.toml");
    let target_config = std::fs::read_to_string(&target_config_path).expect("target config");
    assert!(target_config.contains("canonical_branch = \"trunk\""));
    assert!(target_config.contains("auto_merge = true"));
    assert!(target_config.contains("requires_user_confirmation = false"));
    assert!(target_config.contains("canonical_dirty_policy = \"checkpoint\""));
    assert!(target_config.contains("canonical_auto_commit = true"));
    assert!(target_config.contains("worktree_sync = \"rebase_onto_canonical\""));
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "wo-fix",
            "--kind",
            "maintenance_fix",
            "--title",
            "Update readme",
            "--payload-json",
            r#"{"scope":"README.md"}"#,
        ],
        &app_home,
    );
    let runner = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "wo-fix",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(runner["command"]["worktree"]["mode"], "per_runner");
    let working_directory = runner["command"]["working_directory"]
        .as_str()
        .expect("working directory");
    std::fs::write(
        Path::new(working_directory).join("README.md"),
        "demo\nworker change\n",
    )
    .expect("worker edit");
    std::fs::write(target.join("NOTES.md"), "canonical dirty note\n").expect("canonical edit");
    let migration_path = target
        .join("container")
        .join("main")
        .join("api")
        .join("v1")
        .join("app")
        .join("alembic")
        .join("versions")
        .join("20260616_demo_schema_change.py");
    std::fs::create_dir_all(migration_path.parent().expect("migration parent"))
        .expect("migration dir");
    std::fs::write(&migration_path, "# schema migration\n").expect("canonical migration");
    let result_path = runner["command"]["package"]["result_path"]
        .as_str()
        .expect("result path");
    std::fs::write(
        result_path,
        r#"{"workorder_id":"wo-fix","status":"fixed","summary":"updated README","next_action":"no_action"}"#,
    )
    .expect("result file");

    let import = run_json(&["runner", "import-results", "demo"], &app_home);
    assert_eq!(import["status"], "ok");
    let integration = run_json(&["target", "integrate", "demo"], &app_home);
    assert_eq!(integration["status"], "ok");
    assert_eq!(integration["integrated_count"], 1);
    assert_eq!(integration["blocked_count"], 0);
    assert_eq!(integration["integrations"][0]["status"], "integrated");
    assert_eq!(
        integration["integrations"][0]["worktree_mode"],
        "per_runner"
    );
    assert_eq!(
        integration["integrations"][0]["worktree_path"],
        working_directory
    );
    assert_eq!(
        integration["integrations"][0]["canonical_checkpoint"]["status"],
        "checkpointed"
    );
    assert!(
        integration["integrations"][0]["canonical_checkpoint"]["changed_paths"]
            .as_array()
            .expect("changed paths")
            .iter()
            .any(|path| path.as_str() == Some("NOTES.md"))
    );
    assert!(
        integration["integrations"][0]["canonical_checkpoint"]["changed_paths"]
            .as_array()
            .expect("changed paths")
            .iter()
            .any(|path| path.as_str()
                == Some(
                    "container/main/api/v1/app/alembic/versions/20260616_demo_schema_change.py"
                ))
    );
    assert!(
        integration["integrations"][0]["canonical_checkpoint"]["high_risk_paths"]
            .as_array()
            .expect("high risk paths")
            .iter()
            .any(|path| path.as_str()
                == Some(
                    "container/main/api/v1/app/alembic/versions/20260616_demo_schema_change.py"
                ))
    );
    let checkpoint_buckets = integration["integrations"][0]["canonical_checkpoint"]["buckets"]
        .as_array()
        .expect("checkpoint buckets");
    assert!(checkpoint_buckets.iter().any(|bucket| {
        bucket["bucket"] == "high-risk-local"
            && bucket["paths"]
                .as_array()
                .expect("bucket paths")
                .iter()
                .any(|path| {
                    path.as_str()
                        == Some(
                            "container/main/api/v1/app/alembic/versions/20260616_demo_schema_change.py",
                        )
                })
    }));
    assert!(
        !integration["integrations"][0]["canonical_checkpoint"]["changed_paths"]
            .as_array()
            .expect("changed paths")
            .iter()
            .any(|path| path.as_str() == Some("OTES.md"))
    );
    assert_eq!(
        integration["integrations"][0]["worktree_sync"]["status"],
        "rebased"
    );
    assert_eq!(
        std::fs::read_to_string(target.join("README.md")).expect("canonical readme"),
        "demo\nworker change\n"
    );
    assert_eq!(
        std::fs::read_to_string(target.join("NOTES.md")).expect("canonical note"),
        "canonical dirty note\n"
    );
    assert_eq!(
        std::fs::read_to_string(&migration_path).expect("canonical migration"),
        "# schema migration\n"
    );
    assert_eq!(git_output(&target, &["branch", "--show-current"]), "trunk");
    assert!(git_output(&target, &["log", "-1", "--pretty=%s"]).contains("wo-fix"));
    assert!(git_output(&target, &["log", "-2", "--pretty=%s"])
        .contains("chore(checkpoint): preserve local changes before wo-fix"));
    assert_eq!(git_output(&target, &["status", "--short"]), "");

    let second_integrate = run_json(&["target", "integrate", "demo"], &app_home);
    assert_eq!(second_integrate["status"], "ok");
    assert_eq!(second_integrate["integrations"][0]["status"], "skipped");
    assert_eq!(
        second_integrate["integrations"][0]["reason"],
        "already_integrated"
    );

    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "wo-second",
            "--kind",
            "maintenance_fix",
            "--title",
            "Update readme again",
            "--payload-json",
            r#"{"scope":"README.md"}"#,
        ],
        &app_home,
    );
    let second_runner = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "wo-second",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(second_runner["command"]["worktree"]["mode"], "per_runner");
    let second_working_directory = second_runner["command"]["working_directory"]
        .as_str()
        .expect("second working directory");
    std::fs::write(
        Path::new(second_working_directory).join("README.md"),
        "demo\nworker change\nsecond worker change\n",
    )
    .expect("second worker edit");
    let second_result_path = second_runner["command"]["package"]["result_path"]
        .as_str()
        .expect("second result path");
    std::fs::write(
        second_result_path,
        r#"{"workorder_id":"wo-second","status":"fixed","summary":"updated README again","next_action":"no_action"}"#,
    )
    .expect("second result file");

    let second_import = run_json(&["runner", "import-results", "demo"], &app_home);
    assert_eq!(second_import["status"], "ok");
    let second_integration = run_json(&["target", "integrate", "demo"], &app_home);
    assert_eq!(second_integration["integrated_count"], 1);
    let integrated_second = second_integration["integrations"]
        .as_array()
        .expect("integrations")
        .iter()
        .find(|entry| entry["status"] == "integrated")
        .expect("integrated entry");
    assert_eq!(integrated_second["worktree_mode"], "per_runner");
    assert_eq!(integrated_second["worktree_path"], second_working_directory);
    assert!(git_output(&target, &["log", "-1", "--pretty=%s"]).contains("wo-second"));
    assert_eq!(
        std::fs::read_to_string(target.join("README.md")).expect("canonical readme after second"),
        "demo\nworker change\nsecond worker change\n"
    );
}

#[test]
fn cli_integration_allows_unrelated_secret_dirty_paths_for_per_runner_fix() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo\n").expect("readme");
    init_git_repo(&target);
    git(&target, &["branch", "-M", "trunk"]);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "wo-fix",
            "--kind",
            "maintenance_fix",
            "--title",
            "Update readme",
            "--payload-json",
            r#"{"scope":"README.md"}"#,
        ],
        &app_home,
    );
    let runner = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "wo-fix",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(runner["command"]["worktree"]["mode"], "per_runner");
    let working_directory = runner["command"]["working_directory"]
        .as_str()
        .expect("working directory");
    std::fs::write(
        Path::new(working_directory).join("README.md"),
        "demo\nworker change\n",
    )
    .expect("worker edit");

    let secret_path = target
        .join("container")
        .join("traefik")
        .join("certs")
        .join("local-key.pem");
    std::fs::create_dir_all(secret_path.parent().expect("secret parent")).expect("secret dir");
    std::fs::write(&secret_path, "local test key\n").expect("canonical secret-like dirty path");
    let result_path = runner["command"]["package"]["result_path"]
        .as_str()
        .expect("result path");
    std::fs::write(
        result_path,
        r#"{"workorder_id":"wo-fix","status":"fixed","summary":"updated README","next_action":"no_action"}"#,
    )
    .expect("result file");

    let import = run_json(&["runner", "import-results", "demo"], &app_home);
    assert_eq!(import["status"], "ok");

    let dry_run = run_json(&["target", "integrate", "demo", "--dry-run"], &app_home);
    assert_eq!(dry_run["status"], "ok");
    assert_eq!(dry_run["blocked_count"], 0);
    let planned = dry_run["integrations"]
        .as_array()
        .expect("integrations")
        .iter()
        .find(|entry| entry["status"] == "planned")
        .expect("planned integration");
    assert_eq!(planned["action"], "auto_commit_then_sync_and_fast_forward");
    assert_eq!(
        planned["canonical_checkpoint"]["status"],
        "deferred_dirty_non_overlapping"
    );
    assert_eq!(
        planned["canonical_checkpoint"]["blocked_reason"],
        "canonical_checkpoint_secret_paths"
    );
    assert!(planned["canonical_checkpoint"]["changed_paths"]
        .as_array()
        .expect("canonical changed paths")
        .iter()
        .any(|path| path.as_str() == Some("container/traefik/certs/local-key.pem")));
    assert!(planned["canonical_checkpoint"]["worker_changed_paths"]
        .as_array()
        .expect("worker changed paths")
        .iter()
        .any(|path| path.as_str() == Some("README.md")));

    let integration = run_json(&["target", "integrate", "demo"], &app_home);
    assert_eq!(integration["status"], "ok");
    assert_eq!(integration["integrated_count"], 1);
    assert_eq!(integration["blocked_count"], 0);
    let integrated = integration["integrations"]
        .as_array()
        .expect("integrations")
        .iter()
        .find(|entry| entry["status"] == "integrated")
        .expect("integrated entry");
    assert_eq!(
        integrated["canonical_checkpoint"]["status"],
        "deferred_dirty_non_overlapping"
    );
    assert_eq!(
        std::fs::read_to_string(target.join("README.md")).expect("canonical readme"),
        "demo\nworker change\n"
    );
    assert_eq!(
        std::fs::read_to_string(&secret_path).expect("secret-like local file"),
        "local test key\n"
    );
    let status = git_output(&target, &["status", "--short", "-uall"]);
    assert!(status.contains("?? container/traefik/certs/local-key.pem"));
    assert!(git_output(&target, &["log", "-1", "--pretty=%s"]).contains("wo-fix"));
}

#[test]
fn cli_integration_reuses_single_canonical_checkpoint_for_batch() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo\n").expect("readme");
    std::fs::write(target.join("TODO.md"), "todo\n").expect("todo");
    std::fs::write(target.join("NOTES.md"), "note\n").expect("notes");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    for (id, title, scope) in [
        ("fix-readme", "Update readme", "README.md"),
        ("fix-todo", "Update todo", "TODO.md"),
    ] {
        run_json(
            &[
                "workorder",
                "create",
                "demo",
                "--id",
                id,
                "--kind",
                "maintenance_fix",
                "--title",
                title,
                "--payload-json",
                &format!(r#"{{"scope":"{scope}"}}"#),
            ],
            &app_home,
        );
    }

    let readme_runner = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "fix-readme",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    let todo_runner = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "fix-todo",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    let readme_dir = Path::new(
        readme_runner["command"]["working_directory"]
            .as_str()
            .expect("readme working dir"),
    );
    let todo_dir = Path::new(
        todo_runner["command"]["working_directory"]
            .as_str()
            .expect("todo working dir"),
    );
    std::fs::write(readme_dir.join("README.md"), "demo\nworker readme\n").expect("readme edit");
    std::fs::write(todo_dir.join("TODO.md"), "todo\nworker todo\n").expect("todo edit");
    std::fs::write(target.join("NOTES.md"), "dirty canonical note\n").expect("canonical dirty");
    std::fs::write(
        readme_runner["command"]["package"]["result_path"]
            .as_str()
            .expect("readme result path"),
        r#"{"workorder_id":"fix-readme","status":"fixed","summary":"readme fixed","next_action":"no_action"}"#,
    )
    .expect("readme result");
    std::fs::write(
        todo_runner["command"]["package"]["result_path"]
            .as_str()
            .expect("todo result path"),
        r#"{"workorder_id":"fix-todo","status":"fixed","summary":"todo fixed","next_action":"no_action"}"#,
    )
    .expect("todo result");
    let imported = run_json(&["runner", "import-results", "demo"], &app_home);
    assert_eq!(imported["status"], "ok");

    let dry_run = run_json(&["target", "integrate", "demo", "--dry-run"], &app_home);
    let planned: Vec<_> = dry_run["integrations"]
        .as_array()
        .expect("integrations")
        .iter()
        .filter(|entry| entry["status"] == "planned")
        .collect();
    assert_eq!(planned.len(), 2);
    assert_eq!(planned[0]["canonical_checkpoint"]["reused"], false);
    assert_eq!(planned[1]["canonical_checkpoint"]["reused"], true);

    let integration = run_json(&["target", "integrate", "demo"], &app_home);
    assert_eq!(integration["integrated_count"], 2);
    let integrated: Vec<_> = integration["integrations"]
        .as_array()
        .expect("integrations")
        .iter()
        .filter(|entry| entry["status"] == "integrated")
        .collect();
    assert_eq!(integrated.len(), 2);
    assert_eq!(integrated[0]["canonical_checkpoint"]["reused"], false);
    assert_eq!(integrated[1]["canonical_checkpoint"]["reused"], true);
    assert_eq!(
        std::fs::read_to_string(target.join("README.md")).expect("readme"),
        "demo\nworker readme\n"
    );
    assert_eq!(
        std::fs::read_to_string(target.join("TODO.md")).expect("todo"),
        "todo\nworker todo\n"
    );
    assert_eq!(
        std::fs::read_to_string(target.join("NOTES.md")).expect("notes"),
        "dirty canonical note\n"
    );
    assert_eq!(git_output(&target, &["status", "--short"]), "");
    let log_subjects = git_output(&target, &["log", "--pretty=%s", "-6"]);
    assert_eq!(
        log_subjects
            .lines()
            .filter(|line| line.contains("preserve local changes before"))
            .count(),
        1
    );
}

#[test]
fn cli_can_ingest_handoff_result_file() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "observe",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "wo-exec",
            "--kind",
            "repo_discovery",
            "--title",
            "Handoff worker",
            "--payload-json",
            r#"{"scope":"read_only"}"#,
        ],
        &app_home,
    );
    let started = run_json_with_env(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "wo-exec",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
        &[],
    );
    assert_eq!(started["status"], "handoff_ready");
    assert_eq!(started["command"]["handoff"]["status"], "ready");
    let runner_id = started["runner_id"]
        .as_i64()
        .expect("runner id")
        .to_string();

    let pending = run_json(&["heartbeat", "run", "demo", "--dry-run"], &app_home);
    assert_eq!(pending["dispatch_summary"]["status"], "handoff_pending");
    assert_eq!(
        pending["dispatch_summary"]["reason"],
        "worker_thread_launch_pending"
    );
    assert_eq!(
        pending["dispatch_summary"]["handoff"]["runner_id"],
        started["runner_id"]
    );
    assert_eq!(
        pending["dispatch_summary"]["handoff"]["package"]["prompt_path"],
        started["command"]["package"]["prompt_path"]
    );
    assert_eq!(
        pending["dispatch_summary"]["handoff"]["handoff"]["launch_message"],
        started["command"]["handoff"]["launch_message"]
    );
    assert_eq!(pending["handoff_queue"]["status"], "pending");
    assert_eq!(pending["handoff_queue"]["pending_count"], 1);
    assert_eq!(
        pending["handoff_queue"]["runners"][0]["runner_id"],
        started["runner_id"]
    );
    assert_eq!(
        pending["handoff_queue"]["runners"][0]["handoff"]["launch_message"],
        started["command"]["handoff"]["launch_message"]
    );

    run_json(
        &[
            "runner",
            "mark-started",
            "demo",
            &runner_id,
            "--thread-id",
            "thread-handoff",
        ],
        &app_home,
    );
    let result_path = started["command"]["package"]["result_path"]
        .as_str()
        .expect("result path");
    std::fs::write(
        result_path,
        r#"{"workorder_id":"wo-exec","status":"discovery_no_findings","summary":"handoff completed","next_action":"no_action"}"#,
    )
    .expect("result file");

    let imported = run_json(&["runner", "import-results", "demo"], &app_home);
    assert_eq!(imported["runner_import"]["checked"], 1);
    assert_eq!(
        imported["runner_import"]["runners"][0]["status"],
        "completed_from_result"
    );
    let results = run_json(&["result", "list", "demo"], &app_home);
    assert_eq!(results["results"][0]["workorder_id"], "wo-exec");
    assert_eq!(results["results"][0]["status"], "discovery_no_findings");
    let runner_status = run_json(&["runner", "status", "demo", &runner_id], &app_home);
    assert_eq!(runner_status["runner_status"], "completed_from_result");
    assert_eq!(
        runner_status["command"]["worker_thread_session"]["status"],
        "idle"
    );
    assert_eq!(
        runner_status["command"]["worker_thread_session"]["current_runner_id"],
        Value::Null
    );
}

#[test]
fn cli_heartbeat_keeps_pending_handoff_visible_while_dispatching_read_only_work() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);

    run_json(
        &[
            "workspace",
            "init",
            workspace.to_str().expect("workspace path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "target",
            "add",
            "demo",
            "--repo",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "worker",
            "add",
            "demo",
            "--from-file",
            workspace
                .join("workers")
                .join("repo-maintainer.toml")
                .to_str()
                .expect("repo-maintainer worker path"),
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "fix-active",
            "--kind",
            "maintenance_fix",
            "--title",
            "Fix isolated issue",
            "--payload-json",
            r#"{"mode":"worktree_fix","scope":"README.md"}"#,
        ],
        &app_home,
    );
    let fix = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "fix-active",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(fix["status"], "handoff_ready");
    assert_eq!(fix["command"]["worktree"]["mode"], "per_runner");

    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "scan-safe",
            "--kind",
            "repo_discovery",
            "--title",
            "Inspect read-only scope",
            "--payload-json",
            r#"{"scope":"repository-map","read_only":true}"#,
        ],
        &app_home,
    );

    let heartbeat = run_json(
        &["heartbeat", "run", "demo", "--max-dispatches", "1"],
        &app_home,
    );
    assert_eq!(heartbeat["status"], "ok");
    assert_eq!(heartbeat["dispatch_summary"]["status"], "dispatched");
    assert_eq!(heartbeat["dispatch_summary"]["dispatched_count"], 1);
    assert_eq!(heartbeat["dispatched"][0]["workorder_id"], "scan-safe");
    assert_eq!(
        heartbeat["dispatched"][0]["command"]["worktree"]["mode"],
        "shared_per_target"
    );
    assert_eq!(heartbeat["handoff_queue"]["status"], "pending");
    assert_eq!(heartbeat["handoff_queue"]["pending_count"], 2);
    assert_eq!(
        heartbeat["handoff_queue"]["runners"][0]["runner_id"],
        fix["runner_id"]
    );
    assert_eq!(
        heartbeat["handoff_queue"]["runners"][1]["workorder_id"],
        "scan-safe"
    );

    let workorders = run_json(&["workorder", "list", "demo"], &app_home);
    let items = workorders["workorders"].as_array().expect("workorders");
    let fix_workorder = items
        .iter()
        .find(|item| item["id"] == "fix-active")
        .expect("fix workorder");
    let scan_workorder = items
        .iter()
        .find(|item| item["id"] == "scan-safe")
        .expect("scan workorder");
    assert_eq!(fix_workorder["status"], "handoff_ready");
    assert_eq!(scan_workorder["status"], "handoff_ready");
}

#[test]
fn cli_delayed_mark_started_does_not_rewind_submitted_workorder() {
    let temp = TempDir::new().expect("tempdir");
    let app_home = temp.path().join("app-state");
    let workspace = temp.path().join("codex-automation-control");
    let target = temp.path().join("target-repo");
    std::fs::create_dir(&target).expect("target repo dir");
    std::fs::write(target.join("README.md"), "demo").expect("readme");
    init_git_repo(&target);

    run_json(
        &[
            "init",
            target.to_str().expect("target path"),
            "--workspace",
            workspace.to_str().expect("workspace path"),
            "--target-id",
            "demo",
            "--profile",
            "balanced",
        ],
        &app_home,
    );
    run_json(
        &[
            "workorder",
            "create",
            "demo",
            "--id",
            "wo-delayed",
            "--kind",
            "repo_discovery",
            "--title",
            "Delayed handoff marker",
            "--payload-json",
            r#"{"scope":"tests"}"#,
        ],
        &app_home,
    );
    let dispatched = run_json(
        &[
            "runner",
            "dispatch",
            "demo",
            "--workorder-id",
            "wo-delayed",
            "--worker",
            "repo-maintainer",
        ],
        &app_home,
    );
    assert_eq!(dispatched["status"], "handoff_ready");
    let runner_id = dispatched["runner_id"]
        .as_i64()
        .expect("runner id")
        .to_string();

    let submitted = run_json(
        &[
            "result",
            "submit",
            "demo",
            "--workorder-id",
            "wo-delayed",
            "--status",
            "discovery_findings",
            "--summary",
            "found something",
            "--next-action",
            "create_followup_workorder",
        ],
        &app_home,
    );
    assert_eq!(submitted["workorder_status"], "result_submitted");
    assert_eq!(
        submitted["runner_completion"]["runners"][0]["status"],
        "completed_from_result"
    );

    let late_mark = run_json(
        &[
            "runner",
            "mark-started",
            "demo",
            &runner_id,
            "--thread-id",
            "thread-delayed",
        ],
        &app_home,
    );
    assert_eq!(late_mark["status"], "completed_from_result");
    assert_eq!(late_mark["late_mark_started"], true);
    assert_eq!(late_mark["thread_id_backfilled"], true);
    assert_eq!(late_mark["runner_status_preserved"], true);
    assert_eq!(late_mark["session"]["status"], "idle");
    let runner_status = run_json(&["runner", "status", "demo", &runner_id], &app_home);
    assert_eq!(runner_status["runner_status"], "completed_from_result");
    assert_eq!(
        runner_status["command"]["handoff"]["status"],
        "completed_from_result"
    );
    assert_eq!(
        runner_status["command"]["handoff"]["thread_id"],
        "thread-delayed"
    );
    assert_eq!(
        runner_status["command"]["codex_app_thread"]["thread_id"],
        "thread-delayed"
    );
    assert_eq!(
        runner_status["command"]["worker_thread_session"]["status"],
        "idle"
    );
    assert_eq!(
        runner_status["command"]["worker_thread_session"]["thread_id"],
        "thread-delayed"
    );
    assert_eq!(
        runner_status["command"]["worker_thread_session"]["last_result_id"],
        submitted["result_id"]
    );
    assert_eq!(
        runner_status["command"]["worker_thread_session"]["current_runner_id"],
        Value::Null
    );
    let workorder = run_json(&["workorder", "status", "demo", "wo-delayed"], &app_home);
    assert_eq!(workorder["workorder_status"], "result_submitted");

    let repeated_mark = run_json(
        &[
            "runner",
            "mark-started",
            "demo",
            &runner_id,
            "--thread-id",
            "thread-delayed",
        ],
        &app_home,
    );
    assert_eq!(repeated_mark["status"], "completed_from_result");
    assert_eq!(repeated_mark["thread_id_backfilled"], false);

    let conflict = run_failure(
        &[
            "runner",
            "mark-started",
            "demo",
            &runner_id,
            "--thread-id",
            "different-thread",
        ],
        &app_home,
    );
    assert!(conflict.contains("already marked started with a different thread id"));
}
