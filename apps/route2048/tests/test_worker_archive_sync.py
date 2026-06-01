from __future__ import annotations

import argparse
import importlib.util
import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


CONTROL_PLANE_PATH = Path(__file__).resolve().parents[1] / "control_plane.py"
spec = importlib.util.spec_from_file_location("route2048_control_plane_under_test", CONTROL_PLANE_PATH)
assert spec and spec.loader
control_plane = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control_plane)


class WorkerArchiveSyncTests(unittest.TestCase):
    def init_git_repo(self, repo: Path) -> None:
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
        (repo / "README.md").write_text("test\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=repo, check=True)
        subprocess.run(["git", "checkout", "-q", "-b", "develop"], cwd=repo, check=True)

    def test_network_policy_override_is_effective_for_release_workers(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            config_path.write_text("[sandbox_workspace_write]\nnetwork_access = false\n", encoding="utf-8")

            with patch.object(control_plane, "CODEX_HOME", Path(tmpdir)):
                result = control_plane.codex_config_network_policy(
                    "workspace-write",
                    network_access_override=True,
                )

        self.assertTrue(result["ok"])
        self.assertTrue(result["workspace_write_network_access"])
        self.assertEqual(result["source"], "worker_argv_override")

    def test_build_codex_argv_adds_network_override_only_when_required(self) -> None:
        argv = control_plane.build_codex_argv(
            resume_session_id=None,
            sandbox="workspace-write",
            approval_policy="never",
            network_access_required=True,
        )

        self.assertIn("-c", argv)
        self.assertIn(control_plane.WORKER_NETWORK_CONFIG_OVERRIDE, argv)

    def test_rollout_messages_reads_recent_tail_without_full_file_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "rollout.jsonl"
            old_line = json.dumps(
                {"type": "event_msg", "payload": {"type": "user_message", "message": "old"}},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            recent_line = json.dumps(
                {"type": "event_msg", "payload": {"type": "agent_message", "message": "recent complete"}},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            path.write_text(old_line + "\n" + ("x" * 5000) + "\n" + recent_line + "\n", encoding="utf-8")

            messages = control_plane.rollout_messages(
                {"rollout_path": str(path)},
                max_messages=5,
                tail_bytes=512,
            )

        self.assertEqual(messages, [{"role": "assistant", "text": "recent complete"}])

    def test_duplicate_worker_registry_records_merge_by_session_and_lane(self) -> None:
        old_worker = {
            "created_at": "2026-05-26T10:00:00+09:00",
            "dispatches": [
                {
                    "dispatched_at": "2026-05-26T10:00:00+09:00",
                    "session_id": "session-1",
                    "worker_lane": "release-staging",
                    "workorder_id": "release-staging-old",
                }
            ],
            "last_dispatch_at": "2026-05-26T10:00:00+09:00",
            "last_workorder_id": "release-staging-old",
            "session_id": "session-1",
            "status": "waiting_for_user",
            "worker_lane": "release-staging",
        }
        latest_worker = {
            "created_at": "2026-05-29T10:00:00+09:00",
            "dispatches": [
                {
                    "dispatched_at": "2026-05-29T10:00:00+09:00",
                    "runner_status": "completed",
                    "session_id": "session-1",
                    "worker_lane": "release-staging",
                    "workorder_id": "release-staging-new",
                }
            ],
            "last_dispatch_at": "2026-05-29T10:00:00+09:00",
            "last_workorder_id": "release-staging-new",
            "session_id": "session-1",
            "status": "active",
            "worker_lane": "release-staging",
        }
        workers = {"workers": [old_worker, latest_worker]}

        changed = control_plane.normalize_worker_registry_records(workers, queue=[])

        self.assertTrue(changed)
        self.assertEqual(len(workers["workers"]), 1)
        self.assertEqual(workers["workers"][0]["last_workorder_id"], "release-staging-new")
        self.assertEqual(workers["workers"][0]["status"], "active")
        self.assertEqual(len(workers["workers"][0]["dispatches"]), 2)

    def test_active_worker_reuse_requires_resumeable_session(self) -> None:
        sessionless_worker = {
            "conflict_key": "release/staging",
            "owner_area": "release",
            "session_id": "",
            "status": "active",
            "worker_lane": "release-staging",
        }
        resumable_worker = {
            "conflict_key": "release/staging",
            "owner_area": "release",
            "session_id": "",
            "status": "active",
            "worker_lane": "release-staging",
            "dispatches": [{"session_id": "session-from-dispatch"}],
        }

        self.assertIsNone(
            control_plane.find_active_worker(
                {"workers": [sessionless_worker]},
                "release",
                conflict_key="release/staging",
            )
        )
        self.assertIs(
            control_plane.find_active_worker(
                {"workers": [sessionless_worker, resumable_worker]},
                "release",
                conflict_key="release/staging",
            ),
            resumable_worker,
        )

    def test_worker_dispatch_resumes_from_dispatch_session_id(self) -> None:
        worker = {
            "conflict_key": "release/staging",
            "dispatches": [{"session_id": "session-from-dispatch"}],
            "owner_area": "release",
            "session_id": "",
            "status": "active",
            "worker_lane": "release-staging",
        }
        args = argparse.Namespace(
            allow_merge_resolution=False,
            allow_product_commit=False,
            allow_staging_deploy=True,
            allow_staging_release=True,
            approval_policy="never",
            conflict_key="release/staging",
            display_name="",
            dry_run=True,
            no_reuse=False,
            owner_area="release",
            prompt="Deploy staging.",
            sandbox="workspace-write",
            session_id="",
            timeout_seconds=60,
            wait_workers=False,
            worker_lane="release-staging",
            workorder_id="release-staging-newhead",
        )

        with patch.object(control_plane, "load_workers", return_value={"workers": [worker]}):
            result = control_plane.worker_dispatch(args)

        self.assertEqual(result["dispatch"]["mode"], "resume")
        self.assertIn("resume session-from-dispatch", result["dispatch"]["command"])

    def test_retired_duplicate_worker_record_merges_into_live_record(self) -> None:
        retired_worker = {
            "created_at": "2026-05-26T10:00:00+09:00",
            "dispatches": [
                {
                    "dispatched_at": "2026-05-26T10:00:00+09:00",
                    "session_id": "session-1",
                    "worker_lane": "release-staging",
                    "workorder_id": "release-staging-old",
                }
            ],
            "last_dispatch_at": "2026-05-26T10:00:00+09:00",
            "last_workorder_id": "release-staging-old",
            "retired_at": "2026-05-26T10:30:00+09:00",
            "session_id": "session-1",
            "status": "retired_by_manual_archive",
            "worker_lane": "release-staging",
        }
        live_worker = {
            "created_at": "2026-05-29T10:00:00+09:00",
            "dispatches": [
                {
                    "dispatched_at": "2026-05-29T10:00:00+09:00",
                    "runner_status": "running",
                    "runner_pid": 123,
                    "session_id": "session-1",
                    "worker_lane": "release-staging",
                    "workorder_id": "release-staging-new",
                }
            ],
            "last_dispatch_at": "2026-05-29T10:00:00+09:00",
            "last_workorder_id": "release-staging-new",
            "session_id": "session-1",
            "status": "running",
            "worker_lane": "release-staging",
        }
        workers = {"workers": [retired_worker, live_worker]}

        changed = control_plane.normalize_worker_registry_records(workers, queue=[])

        self.assertTrue(changed)
        self.assertEqual(len(workers["workers"]), 1)
        self.assertEqual(workers["workers"][0]["status"], "running")
        self.assertEqual(workers["workers"][0]["last_workorder_id"], "release-staging-new")
        self.assertEqual(len(workers["workers"][0]["dispatches"]), 2)
        self.assertEqual(workers["workers"][0]["merged_registry_records"][0]["status"], "retired_by_manual_archive")

    def test_refresh_worker_runs_uses_workorder_result_as_authoritative_completion(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            workers_path = root / "workers" / "registry.json"
            queue_path = root / "queue.jsonl"
            workorders_root = root / "workorders"
            worker = {
                "created_at": "2026-05-29T10:00:00+09:00",
                "current_run_id": "run-1",
                "current_workorder_id": "workorder-1",
                "dispatches": [
                    {
                        "runner_pid": 999999,
                        "runner_result_path": "missing.result.json",
                        "runner_run_id": "run-1",
                        "runner_status": "running",
                        "workorder_id": "workorder-1",
                    }
                ],
                "last_workorder_id": "workorder-1",
                "status": "running",
                "worker_lane": "client-app-routes",
            }
            control_plane.write_json(workers_path, {"workers": [worker]})
            queue_path.write_text('{"id":"workorder-1","status":"dispatched"}\n', encoding="utf-8")
            control_plane.write_json(
                workorders_root / "workorder-1.result.json",
                {
                    "changed_files": [],
                    "needs_user": False,
                    "next_action": "no_action",
                    "recommendation": "no_action",
                    "risk": "low",
                    "status": "discovery_no_findings",
                    "summary": "No current issue was found.",
                    "verification": {"already_run": [], "suggested_commands": []},
                    "workorder_id": "workorder-1",
                },
            )

            with (
                patch.object(control_plane, "WORKERS_PATH", workers_path),
                patch.object(control_plane, "QUEUE_PATH", queue_path),
                patch.object(control_plane, "WORKORDERS_ROOT", workorders_root),
                patch.object(
                    control_plane,
                    "terminate_worker_runner_process",
                    return_value={"ok": True, "pid": 999999, "terminated": True, "signal": "SIGTERM"},
                ) as terminate,
            ):
                payload = control_plane.refresh_worker_runs()

            refreshed_worker = payload["workers"]["workers"][0]
            refreshed_dispatch = refreshed_worker["dispatches"][0]
            self.assertTrue(payload["mutated"])
            self.assertEqual(payload["refreshed"][0]["completed_from"], "workorder_result")
            self.assertEqual(refreshed_dispatch["runner_status"], "completed")
            self.assertEqual(refreshed_dispatch["runner_completed_from"], "workorder_result")
            self.assertEqual(refreshed_worker["status"], control_plane.WORKER_STATUS_RESULT_ONLY_COMPLETED)
            self.assertNotIn("current_run_id", refreshed_worker)
            terminate.assert_called_once_with(999999)

    def test_workorder_result_completion_backfills_runner_session_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            runner_result_path = Path(tmpdir) / "runner.result.json"
            control_plane.write_json(
                runner_result_path,
                {
                    "ok": True,
                    "session_id": "session-from-runner",
                    "worker_lane": "release-staging",
                    "workorder_id": "release-staging-head",
                },
            )
            worker = {
                "current_run_id": "run-1",
                "current_workorder_id": "release-staging-head",
                "status": "running",
                "worker_lane": "release-staging",
            }
            dispatch = {
                "runner_pid": 999999,
                "runner_result_path": str(runner_result_path),
                "runner_run_id": "run-1",
                "runner_status": "running",
                "workorder_id": "release-staging-head",
            }
            result = {
                "needs_user": True,
                "next_action": "ask_user",
                "recommendation": "ask_user",
                "risk": "medium",
                "session_id": "",
                "status": "staging_deploy_blocked",
                "summary": "Deploy blocked.",
                "verification": {"already_run": [], "suggested_commands": []},
                "workorder_id": "release-staging-head",
            }

            with patch.object(
                control_plane,
                "terminate_worker_runner_process",
                return_value={"ok": True, "pid": 999999, "terminated": False, "reason": "already_exited"},
            ):
                payload = control_plane.mark_dispatch_completed_from_workorder_result(
                    worker,
                    dispatch,
                    Path(tmpdir) / "release-staging-head.result.json",
                    result,
                )

        self.assertEqual(payload["session_id"], "session-from-runner")
        self.assertEqual(worker["session_id"], "session-from-runner")
        self.assertEqual(dispatch["session_id"], "session-from-runner")
        self.assertEqual(worker["status"], "active")
        self.assertEqual(dispatch["worker_start_state"], control_plane.WORKER_START_COMPLETED)

    def test_worker_sync_backfills_result_session_id_from_runner_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            workers_path = root / "workers" / "registry.json"
            queue_path = root / "queue.jsonl"
            workorders_root = root / "workorders"
            runner_result_path = root / "workers" / "runs" / "run-1.result.json"
            workorder_id = "release-staging-head"
            control_plane.write_json(
                runner_result_path,
                {
                    "ok": True,
                    "session_id": "session-from-runner",
                    "worker_lane": "release-staging",
                    "workorder_id": workorder_id,
                },
            )
            control_plane.write_json(
                workers_path,
                {
                    "workers": [
                        {
                            "dispatches": [
                                {
                                    "runner_result_path": str(runner_result_path),
                                    "runner_run_id": "run-1",
                                    "runner_status": "completed",
                                    "workorder_id": workorder_id,
                                }
                            ],
                            "last_workorder_id": workorder_id,
                            "owner_area": "release",
                            "session_id": "",
                            "status": control_plane.WORKER_STATUS_RESULT_ONLY_COMPLETED,
                            "worker_lane": "release-staging",
                        }
                    ]
                },
            )
            queue_path.write_text(
                '{"id":"release-staging-head","kind":"staging_release","status":"dispatched"}\n',
                encoding="utf-8",
            )
            control_plane.write_json(
                workorders_root / f"{workorder_id}.result.json",
                {
                    "changed_files": [],
                    "needs_user": True,
                    "next_action": "ask_user",
                    "recommendation": "ask_user",
                    "risk": "medium",
                    "status": "staging_deploy_blocked",
                    "summary": "Deploy blocked.",
                    "verification": {"already_run": [], "suggested_commands": []},
                    "workorder_id": workorder_id,
                },
            )
            args = argparse.Namespace(
                dry_run=False,
                force_sync=False,
                result_file="",
                result_files=None,
                workorder_id=workorder_id,
                write_report=False,
            )

            with (
                patch.object(control_plane, "WORKERS_PATH", workers_path),
                patch.object(control_plane, "QUEUE_PATH", queue_path),
                patch.object(control_plane, "WORKORDERS_ROOT", workorders_root),
            ):
                payload = control_plane.worker_sync(args)
                queue = control_plane.read_queue()
                workers = control_plane.load_workers()

        self.assertTrue(payload["mutated"])
        self.assertEqual(queue[0]["session_id"], "session-from-runner")
        self.assertEqual(workers["workers"][0]["session_id"], "session-from-runner")
        self.assertEqual(workers["workers"][0]["status"], control_plane.WORKER_WAITING_STATUS)

    def test_digest_command_refreshes_worker_results_before_building_digest(self) -> None:
        digest = {"counts": {}, "operator_inbox": {}}
        refresh = {"mutated": True, "refreshed": [{"workorder_id": "workorder-1"}]}

        with (
            patch.object(control_plane, "final_worker_refresh", return_value=refresh) as final_refresh,
            patch.object(control_plane, "build_control_plane_digest", return_value=digest) as build_digest,
            patch.object(control_plane, "control_plane_digest_text", return_value="digest"),
        ):
            payload = control_plane.digest_command()

        final_refresh.assert_called_once_with()
        build_digest.assert_called_once_with()
        self.assertTrue(payload["mutated"])
        self.assertEqual(payload["refresh"], refresh)
        self.assertEqual(payload["digest"], digest)

    def test_stale_release_queue_items_are_superseded_by_new_develop_head(self) -> None:
        queue = [
            {
                "id": "release-staging-oldhead",
                "kind": "staging_release",
                "needs_user": True,
                "source_head": "oldhead",
                "status": "needs_user",
            }
        ]

        with patch.object(
            control_plane,
            "release_status",
            return_value={"env": "staging", "source_head": "newhead123456"},
        ):
            changed = control_plane.supersede_stale_release_items(queue)

        self.assertTrue(changed)
        self.assertEqual(queue[0]["status"], "superseded")
        self.assertFalse(queue[0]["needs_user"])
        self.assertEqual(queue[0]["superseded_by"], "release-staging-newhead12345")

    def test_sessionless_completed_release_worker_is_retired_when_queue_is_closed(self) -> None:
        queue = [
            {"id": "release-staging-old", "kind": "staging_release", "status": "superseded"},
            {"id": "release-staging-new", "kind": "staging_release", "status": "closed_by_user"},
        ]
        worker = {
            "dispatches": [
                {
                    "runner_status": "completed",
                    "workorder_id": "release-staging-old",
                },
                {
                    "runner_status": "completed",
                    "workorder_id": "release-staging-new",
                },
            ],
            "last_workorder_id": "release-staging-new",
            "session_id": "",
            "status": "active",
            "worker_lane": "release-staging",
        }
        workers = {"workers": [worker]}

        changed = control_plane.retire_sessionless_completed_release_workers(queue, workers)

        self.assertTrue(changed)
        self.assertEqual(worker["status"], "retired_after_queue_closed")
        self.assertEqual(worker["retired_by"], "worker_registry_cleanup")
        self.assertIn("sessionless release-staging", worker["retired_reason"])

    def test_sessionless_release_worker_stays_active_when_latest_queue_item_is_open(self) -> None:
        queue = [
            {"id": "release-staging-open", "kind": "staging_release", "status": "needs_user"},
        ]
        worker = {
            "dispatches": [
                {
                    "runner_status": "completed",
                    "workorder_id": "release-staging-open",
                },
            ],
            "last_workorder_id": "release-staging-open",
            "session_id": "",
            "status": "active",
            "worker_lane": "release-staging",
        }

        changed = control_plane.retire_sessionless_completed_release_workers(queue, {"workers": [worker]})

        self.assertFalse(changed)
        self.assertEqual(worker["status"], "active")

    def test_worker_run_sync_does_not_reopen_closed_release_item(self) -> None:
        queue = [
            {
                "conflict_key": "release/staging",
                "dispatch_worker_lane": "release-staging",
                "id": "release-staging-old",
                "kind": "staging_release",
                "status": "superseded",
                "worker_run_id": "run-1",
                "worker_run_status": "failed",
            }
        ]
        workers = {
            "workers": [
                {
                    "dispatches": [
                        {
                            "conflict_key": "release/staging",
                            "runner_error": "worker failed after the item was superseded",
                            "runner_run_id": "run-1",
                            "runner_status": "failed",
                            "worker_lane": "release-staging",
                            "workorder_id": "release-staging-old",
                        }
                    ],
                    "last_workorder_id": "release-staging-old",
                    "status": "needs_attention",
                    "worker_lane": "release-staging",
                }
            ]
        }

        changed = control_plane.sync_queue_worker_run_state(queue, workers)

        self.assertFalse(changed)
        self.assertEqual(queue[0]["status"], "superseded")
        self.assertNotIn("worker_failure_phase", queue[0])
        self.assertNotIn("worker_infra_error", queue[0])

    def test_release_status_blocks_migration_diff_before_worker_dispatch(self) -> None:
        with (
            patch.object(control_plane, "git_branch", return_value="develop"),
            patch.object(control_plane, "git_status_lines", return_value=[]),
            patch.object(control_plane, "git_rev", side_effect=lambda ref, cwd=control_plane.CANONICAL_PRODUCT_ROOT: f"{ref}-head"),
            patch.object(control_plane, "git_left_right", return_value=(1, 0)),
            patch.object(
                control_plane,
                "release_migration_paths",
                return_value=["container/main/api/v1/app/alembic/versions/20260529_add_table.py"],
            ),
        ):
            status = control_plane.release_status("staging")

        self.assertTrue(status["candidate"])
        self.assertTrue(status["blocked"])
        self.assertFalse(status["deployable"])
        self.assertIn("release includes DB migration path(s)", status["blockers"][-1])

    def test_sensitive_dirty_paths_are_execution_gated_not_commit_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            self.init_git_repo(repo)
            paths = [
                "client/src/app/auth/page.tsx",
                "container/main/api/v1/app/alembic/versions/20260601_drop_user_roles.py",
                "container/payments/api/v1/app/src/app/dependencies/auth.py",
                "package.json",
            ]
            for path in paths:
                file_path = repo / path
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_text("{}\n" if path == "package.json" else "# changed\n", encoding="utf-8")

            status = control_plane.dirty_commit_status_for(
                repo,
                root_field="canonical_product_root",
                root_label="canonical checkout",
                required_branch="develop",
            )

        self.assertTrue(status["committable"])
        self.assertFalse(status["blocked"])
        self.assertEqual(status["blocked_entries"], [])
        execution_gated_paths = {entry["path"] for entry in status["execution_gated_entries"]}
        self.assertEqual(execution_gated_paths, set(paths))
        committed_paths = {
            path
            for entries in status["committable_groups"].values()
            for entry in entries
            for path in entry["paths"]
        }
        self.assertEqual(committed_paths, set(paths))

    def test_ignored_generated_path_still_blocks_auto_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            self.init_git_repo(repo)
            (repo / ".gitignore").write_text("generated/\n", encoding="utf-8")
            generated = repo / "generated/output.txt"
            generated.parent.mkdir(parents=True, exist_ok=True)
            generated.write_text("tracked generated\n", encoding="utf-8")
            subprocess.run(["git", "add", ".gitignore"], cwd=repo, check=True)
            subprocess.run(["git", "add", "-f", "generated/output.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "track generated fixture"], cwd=repo, check=True)
            generated.write_text("changed generated\n", encoding="utf-8")

            status = control_plane.dirty_commit_status_for(
                repo,
                root_field="canonical_product_root",
                root_label="canonical checkout",
                required_branch="develop",
            )

        self.assertFalse(status["committable"])
        self.assertTrue(status["blocked"])
        self.assertEqual(status["blocked_entries"][0]["path"], "generated/output.txt")
        self.assertEqual(status["blocked_entries"][0]["reason"], "ignored/generated path")

    def test_secret_scan_allows_openai_env_key_name_placeholder(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            self.init_git_repo(repo)
            test_file = repo / "test_title_generation.py"
            test_file.write_text('env = SimpleNamespace(OPENAI_API_KEY="test-key")\n', encoding="utf-8")
            subprocess.run(["git", "add", "test_title_generation.py"], cwd=repo, check=True)

            control_plane.ensure_no_secret_like_staged_diff(["test_title_generation.py"], cwd=repo)

    def test_secret_scan_allows_sensitive_env_key_name_assertion(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            self.init_git_repo(repo)
            test_file = repo / "test_auth0_admin_access_contract.py"
            test_file.write_text('assert "AUTH0_CLIENT_SECRET" not in script\n', encoding="utf-8")
            subprocess.run(["git", "add", "test_auth0_admin_access_contract.py"], cwd=repo, check=True)

            control_plane.ensure_no_secret_like_staged_diff(["test_auth0_admin_access_contract.py"], cwd=repo)

    def test_secret_scan_blocks_sensitive_env_assignment(self) -> None:
        examples = {
            "shell": 'AUTH0_CLIENT_SECRET="placeholder"\n',
            "json": '"AUTH0_CLIENT_SECRET": "placeholder"\n',
            "export": 'export AWS_SECRET_ACCESS_KEY="placeholder"\n',
        }
        for name, content in examples.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmpdir:
                repo = Path(tmpdir)
                self.init_git_repo(repo)
                test_file = repo / f"{name}.txt"
                test_file.write_text(content, encoding="utf-8")
                subprocess.run(["git", "add", test_file.name], cwd=repo, check=True)

                with self.assertRaises(SystemExit):
                    control_plane.ensure_no_secret_like_staged_diff([test_file.name], cwd=repo)

    def test_secret_scan_blocks_openai_secret_value(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = Path(tmpdir)
            self.init_git_repo(repo)
            test_file = repo / "leak.py"
            test_file.write_text('OPENAI_API_KEY="sk-proj-' + ("A" * 32) + '"\n', encoding="utf-8")
            subprocess.run(["git", "add", "leak.py"], cwd=repo, check=True)

            with self.assertRaises(SystemExit):
                control_plane.ensure_no_secret_like_staged_diff(["leak.py"], cwd=repo)

    def test_short_snapshot_lanes_continue_multi_action(self) -> None:
        for action in (
            "worker_sync",
            "canonical_auto_commit",
            "product_worktree_auto_commit",
            "product_worktree_integrate",
            "product_worktree_sync",
            "dispatch_release",
        ):
            with self.subTest(action=action):
                self.assertTrue(control_plane.control_step_should_continue({"action": action, "mutated": True}))
                self.assertTrue(control_plane.control_step_should_continue({"action": action, "mutated": False}))

    def test_dirty_worktree_sync_blocker_allows_read_only_followup(self) -> None:
        result = {
            "action": "product_worktree_sync_blocked",
            "product_worktree": {"blockers": [control_plane.PRODUCT_WORKTREE_DIRTY_ONLY_BLOCKER]},
        }

        self.assertTrue(control_plane.control_step_should_continue(result))

    def test_default_management_budget_allows_commit_sync_and_dispatch(self) -> None:
        self.assertGreaterEqual(control_plane.DEFAULT_MAX_MANAGEMENT_ACTIONS, 16)

    def test_dry_run_previews_multiple_short_lanes_before_dispatch_batch(self) -> None:
        args = argparse.Namespace(
            dry_run=True,
            force_notify=False,
            max_management_actions=4,
            max_worker_dispatches=6,
            progress_jsonl=False,
            send_gmail=False,
            deploy_env="staging",
        )
        steps = [
            {"ok": True, "mutated": False, "action": "canonical_auto_commit"},
            {"ok": True, "mutated": False, "action": "product_worktree_sync"},
            {"ok": True, "mutated": False, "action": "dispatch_batch", "dispatch_count": 2},
        ]

        with patch.object(control_plane, "critical_preflight_pending", return_value=True), patch.object(
            control_plane,
            "control_run_one_step",
            side_effect=steps,
        ):
            payload = control_plane.control_run_once(args)

        self.assertEqual(payload["action"], "multi_action")
        self.assertEqual([step["action"] for step in payload["actions"]], ["canonical_auto_commit", "product_worktree_sync", "dispatch_batch"])

    def test_read_only_dispatch_mode_skips_fix_and_decision_items(self) -> None:
        fix_item = {
            "id": "fix-item",
            "kind": "legacy_finding_fix",
            "owner_area": "main",
            "status": "pending",
            "conflict_key": "main/quota-usage",
            "dispatch_worker_lane": "main-quota-usage",
        }
        decision_item = {
            "id": "decision-item",
            "kind": control_plane.DECISION_WORKORDER_KIND,
            "owner_area": "main",
            "status": "pending",
            "conflict_key": "main/api-contracts",
            "dispatch_worker_lane": "main-api-contracts",
        }
        discovery_item = {
            "id": "discovery-item",
            "kind": "discovery_scan",
            "owner_area": "client",
            "status": "pending",
            "conflict_key": "client/app-routes",
            "dispatch_worker_lane": "client-app-routes",
        }

        item, action, _notes, _append = control_plane.next_worker_batch_item(
            [fix_item, decision_item, discovery_item],
            discovery_dispatches=0,
            planned_discovery_items=[],
            edit_excluded_routing_keys=set(),
            fix_excluded_routing_keys=set(),
            read_excluded_routing_keys=set(),
            decision_dispatches=0,
            fix_dispatches=0,
            max_decision_dispatches=1,
            max_discovery_dispatches=4,
            max_fix_dispatches=6,
            read_only_dispatch_only=True,
        )

        self.assertEqual(item["id"], "discovery-item")
        self.assertEqual(action, "dispatch_pending")

    def test_worker_runtime_truth_separates_reusable_threads_from_running_processes(self) -> None:
        workers = {
            "workers": [
                {"status": "active", "session_id": "session-active", "dispatches": []},
                {
                    "status": "running",
                    "session_id": "",
                    "dispatches": [
                        {
                            "runner_pid": 111,
                            "runner_status": "running",
                            "worker_start_state": control_plane.WORKER_START_UNTRACKED,
                        }
                    ],
                },
                {
                    "status": "running",
                    "session_id": "session-stale",
                    "dispatches": [{"runner_pid": 222, "runner_status": "running"}],
                },
                {"status": control_plane.WORKER_WAITING_STATUS, "dispatches": []},
            ]
        }

        with patch.object(control_plane, "pid_is_running", side_effect=lambda pid: pid == 111):
            summary = control_plane.worker_runtime_truth_summary(workers)

        self.assertEqual(summary["reusable_worker_threads"], 1)
        self.assertEqual(summary["running_worker_processes"], 1)
        self.assertEqual(summary["running_workers_without_session"], 1)
        self.assertEqual(summary["stale_running_workers"], 1)
        self.assertEqual(summary["waiting_workers"], 1)

    def test_dry_run_auto_commit_summary_reports_planned_groups(self) -> None:
        summary = control_plane.action_result_summary(
            {
                "action": "canonical_auto_commit",
                "auto_commit": {"would_commit_count": 3},
            }
        )

        self.assertIn("3 group", summary)
        self.assertIn("予定", summary)

    def test_stale_needs_attention_worker_does_not_block_read_only_discovery(self) -> None:
        worker = {
            "conflict_key": "main/agent-runtime",
            "owner_area": "main",
            "status": "needs_attention",
            "worker_lane": "main-agent-runtime",
            "dispatches": [
                {
                    "runner_finished_at": "2026-05-27T16:21:44+09:00",
                    "runner_status": "failed",
                    "workorder_id": "discovery-old-main-agent-runtime",
                }
            ],
        }

        with patch.object(control_plane, "timestamp_age_hours", return_value=13):
            blocked = control_plane.read_unavailable_worker_routing_keys({"workers": [worker]})

        self.assertNotIn("main/agent-runtime", blocked)

    def test_recent_needs_attention_worker_still_blocks_read_only_discovery(self) -> None:
        worker = {
            "conflict_key": "main/agent-runtime",
            "owner_area": "main",
            "status": "needs_attention",
            "worker_lane": "main-agent-runtime",
            "dispatches": [
                {
                    "runner_finished_at": "2026-05-30T16:21:44+09:00",
                    "runner_status": "failed",
                    "workorder_id": "discovery-current-main-agent-runtime",
                }
            ],
        }

        with patch.object(control_plane, "timestamp_age_hours", return_value=1):
            blocked = control_plane.read_unavailable_worker_routing_keys({"workers": [worker]})

        self.assertIn("main/agent-runtime", blocked)

    def test_completed_same_day_discovery_allows_followup_round(self) -> None:
        queue = [
            {
                "created_at": "2026-06-01T08:25:05+09:00",
                "dispatch_owner_area": "main",
                "dispatch_worker_lane": "main-chat-artifacts",
                "id": "discovery-20260601-main-chat-artifacts",
                "kind": "discovery_scan",
                "owner_area": "main",
                "status": "reviewed",
            }
        ]

        with patch.object(control_plane, "local_date_key", return_value="20260601"):
            candidates = control_plane.discovery_queue_candidates(queue, set())

        ids = [item["id"] for item in candidates]
        self.assertIn("discovery-20260601-main-chat-artifacts-r2", ids)

    def test_active_same_day_discovery_still_blocks_duplicate_round(self) -> None:
        queue = [
            {
                "created_at": "2026-06-01T08:25:05+09:00",
                "dispatch_owner_area": "main",
                "dispatch_worker_lane": "main-chat-artifacts",
                "id": "discovery-20260601-main-chat-artifacts",
                "kind": "discovery_scan",
                "owner_area": "main",
                "status": "dispatched",
            }
        ]

        with patch.object(control_plane, "local_date_key", return_value="20260601"):
            candidates = control_plane.discovery_queue_candidates(queue, set())

        ids = [item["id"] for item in candidates]
        self.assertNotIn("discovery-20260601-main-chat-artifacts", ids)
        self.assertNotIn("discovery-20260601-main-chat-artifacts-r2", ids)

    def test_waiting_worker_does_not_block_autonomous_fix_candidate(self) -> None:
        worker = {
            "conflict_key": "main/chat-artifacts",
            "owner_area": "main",
            "status": control_plane.WORKER_WAITING_STATUS,
            "worker_lane": "main-chat-artifacts",
        }
        queue = [
            {
                "dispatch_owner_area": "main",
                "dispatch_worker_lane": "main-chat-artifacts",
                "id": "discovery-safe-chat",
                "kind": "discovery_scan",
                "needs_user": False,
                "next_action": "fix_with_worker",
                "owner_area": "main",
                "result_status": "safe_fix_candidate",
                "risk": "low",
                "status": "reviewed",
                "title": "safe local chat fix",
            }
        ]

        blocked = control_plane.fix_unavailable_worker_routing_keys({"workers": [worker]})
        candidates = control_plane.reviewed_fix_candidates(queue, blocked)

        self.assertEqual(blocked, set())
        self.assertEqual([candidate["id"] for candidate in candidates], ["discovery-safe-chat"])

    def test_running_worker_blocks_autonomous_fix_candidate_same_lane(self) -> None:
        worker = {
            "conflict_key": "main/chat-artifacts",
            "owner_area": "main",
            "status": "running",
            "worker_lane": "main-chat-artifacts",
        }
        queue = [
            {
                "dispatch_owner_area": "main",
                "dispatch_worker_lane": "main-chat-artifacts",
                "id": "discovery-safe-chat",
                "kind": "discovery_scan",
                "needs_user": False,
                "next_action": "fix_with_worker",
                "owner_area": "main",
                "result_status": "safe_fix_candidate",
                "risk": "low",
                "status": "reviewed",
                "title": "safe local chat fix",
            }
        ]

        blocked = control_plane.fix_unavailable_worker_routing_keys({"workers": [worker]})
        candidates = control_plane.reviewed_fix_candidates(queue, blocked)

        self.assertIn("main/chat-artifacts", blocked)
        self.assertEqual(candidates, [])

    def test_new_discovery_gets_batch_slot_before_legacy_revalidation(self) -> None:
        legacy_item = {
            "id": "legacy-main",
            "kind": "legacy_finding_import",
            "owner_area": "main",
            "status": "pending",
            "title": "old legacy item",
        }
        discovery_item = {
            "id": "discovery-today-main",
            "kind": "discovery_scan",
            "owner_area": "main",
            "status": "pending",
            "title": "new discovery",
        }

        item, action, _notes, should_append = control_plane.next_worker_batch_item(
            [legacy_item],
            discovery_dispatches=0,
            planned_discovery_items=[discovery_item],
            edit_excluded_routing_keys=set(),
            fix_excluded_routing_keys=set(),
            read_excluded_routing_keys=set(),
            decision_dispatches=0,
            fix_dispatches=0,
            max_decision_dispatches=1,
            max_discovery_dispatches=1,
            max_fix_dispatches=3,
        )

        self.assertEqual(item["id"], "discovery-today-main")
        self.assertEqual(action, "queue_and_dispatch_discovery")
        self.assertTrue(should_append)

    def test_discovery_planner_uses_llm_selection_order(self) -> None:
        queue: list[dict[str, object]] = []

        with (
            patch.object(control_plane, "local_date_key", return_value="20260530"),
            patch.object(control_plane, "discovery_signal_context", return_value={"queue_counts": {}}),
            patch.object(
                control_plane,
                "run_discovery_planner_llm",
                return_value={
                    "ok": True,
                    "selected_ids": [
                        "discovery-20260530-payments-plan-billing",
                        "discovery-20260530-client-app-routes",
                    ],
                    "reason_ja": "課金契約とアプリルートが相互影響しやすいため先に見ます。",
                    "confidence": 0.88,
                },
            ),
        ):
            plan = control_plane.plan_discovery_batch(
                queue,
                set(),
                max_dispatches=4,
                use_llm=True,
            )

        self.assertEqual(
            [item["id"] for item in plan["items"]],
            [
                "discovery-20260530-payments-plan-billing",
                "discovery-20260530-client-app-routes",
            ],
        )
        self.assertEqual(plan["items"][0]["discovery_planner"]["source"], "llm")
        self.assertIn("課金契約", plan["items"][0]["discovery_planner"]["reason_ja"])

    def test_discovery_planner_fallback_selects_multiple_candidates(self) -> None:
        queue: list[dict[str, object]] = []

        with (
            patch.object(control_plane, "local_date_key", return_value="20260530"),
            patch.object(control_plane, "discovery_signal_context", return_value={"queue_counts": {}}),
            patch.object(
                control_plane,
                "run_discovery_planner_llm",
                return_value={
                    "ok": False,
                    "selected_ids": [],
                    "reason_ja": "planner failed",
                    "confidence": 0,
                },
            ),
        ):
            plan = control_plane.plan_discovery_batch(
                queue,
                set(),
                max_dispatches=3,
                use_llm=True,
            )

        self.assertEqual(len(plan["items"]), 3)
        self.assertEqual(plan["items"][0]["id"], "discovery-20260530-runtime-session-orchestration")

    def test_worker_result_evidence_sanitizes_absolute_paths(self) -> None:
        result = control_plane.normalize_worker_result(
            {
                "changed_files": [f"{control_plane.WORKSPACE_ROOT}/apps/route2048/client/src/app/page.tsx"],
                "needs_user": False,
                "next_action": "fix_with_worker",
                "recommendation": "safe_fix_candidate",
                "risk": "low",
                "status": "safe_fix_candidate",
                "summary": "Evidence contains local paths but the issue is valid.",
                "verification": {
                    "already_run": [
                        {
                            "command": f"sed -n '1,20p' {control_plane.CANONICAL_PRODUCT_ROOT}/client/src/app/page.tsx",
                            "result": f"{control_plane.CANONICAL_PRODUCT_ROOT}/client/src/app/page.tsx\n/Users/takatoshi/.fly/config.yml\n/subscriptions/create remains an API route, not a file path.",
                        }
                    ],
                    "suggested_commands": [],
                },
                "workorder_id": "workorder-1",
            }
        )

        evidence = result["verification"]["already_run"][0]
        self.assertEqual(result["changed_files"], ["apps/route2048/client/src/app/page.tsx"])
        self.assertIn("apps/route2048/client/src/app/page.tsx", evidence["command"])
        self.assertIn("apps/route2048/client/src/app/page.tsx", evidence["result"])
        self.assertIn("<absolute-path-redacted>", evidence["result"])
        self.assertIn("/subscriptions/create", evidence["result"])
        self.assertNotIn(str(control_plane.WORKSPACE_ROOT), evidence["result"])

    def test_worker_result_changed_files_rejects_unknown_absolute_path(self) -> None:
        with self.assertRaises(SystemExit):
            control_plane.normalize_worker_result(
                {
                    "changed_files": ["/tmp/outside.txt"],
                    "needs_user": False,
                    "recommendation": "no_action",
                    "risk": "low",
                    "status": "discovery_no_findings",
                    "summary": "No issue.",
                    "verification": {"already_run": [], "suggested_commands": []},
                    "workorder_id": "workorder-1",
                }
            )

    def test_unsynced_result_paths_ignores_sanitizer_only_digest_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            workorders_root = Path(tmpdir)
            result_path = workorders_root / "workorder-1.result.json"
            payload = {
                "changed_files": [],
                "needs_user": False,
                "next_action": "fix_with_worker",
                "recommendation": "safe_fix_candidate",
                "risk": "low",
                "status": "safe_fix_candidate",
                "summary": "Same core result.",
                "user_message_ja": "同じ内容です。",
                "verification": {
                    "already_run": [
                        {
                            "command": f"sed -n '1,20p' {control_plane.CANONICAL_PRODUCT_ROOT}/client/src/app/page.tsx",
                            "result": f"{control_plane.CANONICAL_PRODUCT_ROOT}/client/src/app/page.tsx",
                        }
                    ],
                    "suggested_commands": [],
                },
                "workorder_id": "workorder-1",
            }
            control_plane.write_json(result_path, payload)
            queue = [
                {
                    "id": "workorder-1",
                    "result_digest": "legacy-digest-before-sanitizer",
                    "result_path": control_plane.workspace_relative(result_path),
                    "result_status": "safe_fix_candidate",
                    "result_summary": "Same core result.",
                    "result_user_message_ja": "同じ内容です。",
                    "risk": "low",
                    "status": "reviewed",
                }
            ]

            with patch.object(control_plane, "WORKORDERS_ROOT", workorders_root):
                paths = control_plane.unsynced_result_paths(queue)

        self.assertEqual(paths, [])

    def test_queue_core_match_does_not_hide_stale_worker_infra_error(self) -> None:
        result = {
            "risk": "medium",
            "status": "discovery_findings",
            "summary": "Same core result.",
            "user_message_ja": "同じ内容です。",
        }
        item = {
            "result_path": "codex-automation/apps/route2048/workorders/workorder-1.result.json",
            "result_status": "discovery_findings",
            "result_summary": "Same core result.",
            "result_user_message_ja": "同じ内容です。",
            "risk": "medium",
            "worker_infra_error": "old invalid schema",
        }

        self.assertFalse(
            control_plane.queue_result_core_matches(
                item,
                result,
                Path("/Users/takatoshi/workspace/codex-automation/apps/route2048/workorders/workorder-1.result.json"),
            )
        )

    def test_next_autonomous_step_prioritizes_deployable_release_over_close_candidates(self) -> None:
        digest = {
            "counts": {
                "close_candidates": 3,
                "safe_fix_candidates_unblocked": 0,
                "stale_decision_items": 0,
                "unsynced_worker_results": 0,
                "waiting_queue_items": 2,
            },
            "product_worktree": {"action": "none"},
            "release": {
                "candidate": True,
                "deployable": True,
                "source_ahead": 16,
            },
        }

        step = control_plane.next_autonomous_step_from_digest(digest)

        self.assertIn("staging release worker", step)
        self.assertIn("16 commit", step)

    def test_next_autonomous_step_reports_canonical_auto_commit_before_release(self) -> None:
        digest = {
            "canonical_checkout": {
                "committable": True,
                "dirty_count": 5,
            },
            "counts": {
                "close_candidates": 0,
                "safe_fix_candidates_unblocked": 0,
                "stale_decision_items": 0,
                "unsynced_worker_results": 0,
                "waiting_queue_items": 0,
            },
            "product_worktree": {"action": "none"},
            "release": {
                "candidate": True,
                "deployable": True,
                "source_ahead": 16,
            },
        }

        step = control_plane.next_autonomous_step_from_digest(digest)

        self.assertIn("canonical checkout", step)
        self.assertIn("5 件", step)
        self.assertNotIn("staging release worker", step)

    def test_next_autonomous_step_only_mentions_cleanup_as_low_priority_visibility(self) -> None:
        digest = {
            "counts": {
                "close_candidates": 3,
                "safe_fix_candidates_unblocked": 0,
                "stale_decision_items": 0,
                "unsynced_worker_results": 0,
                "waiting_queue_items": 0,
            },
            "product_worktree": {"action": "none"},
            "release": {
                "candidate": False,
                "deployable": False,
            },
            "next_discovery": None,
        }

        step = control_plane.next_autonomous_step_from_digest(digest)

        self.assertIn("残っています", step)
        self.assertIn("通常の探索・修正・release", step)
        self.assertNotIn("再利用できる worker を戻します", step)

    def test_git_fetch_retries_ref_lock_races(self) -> None:
        failure = subprocess.CompletedProcess(
            ["git", "fetch"],
            1,
            stdout="",
            stderr="error: cannot lock ref 'refs/remotes/origin/develop': is at old but expected older",
        )
        success = subprocess.CompletedProcess(["git", "fetch"], 0, stdout="", stderr="")

        with patch.object(control_plane, "git_run", side_effect=[failure, success]) as git_run:
            result = control_plane.git_fetch_with_retry(
                ["fetch", "--quiet", "origin", "+refs/heads/develop:refs/remotes/origin/develop"],
                cwd=Path("/tmp"),
                description="fetch failed",
            )

        self.assertEqual(result.returncode, 0)
        self.assertEqual(git_run.call_count, 2)

    def test_archive_codex_thread_reports_missing_rows_as_not_archived(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "state_5.sqlite"
            with sqlite3.connect(db_path) as connection:
                connection.execute(
                    """
                    create table threads (
                        id text primary key,
                        rollout_path text,
                        title text,
                        cwd text,
                        archived integer default 0,
                        archived_at integer,
                        created_at integer,
                        updated_at integer,
                        created_at_ms integer,
                        updated_at_ms integer,
                        preview text
                    )
                    """
                )

            with patch.object(control_plane, "CODEX_STATE_DB_PATH", db_path):
                result = control_plane.archive_codex_thread("missing-session")

            self.assertFalse(result["ok"])
            self.assertFalse(result["archived"])
            self.assertEqual(result["reason"], "thread record missing")

    def test_retired_worker_with_stale_registry_archive_retries_db_archive(self) -> None:
        worker = {
            "session_id": "session-1",
            "status": "retired_after_reflected_commit",
            "retired_at": "2026-05-27T16:20:47+09:00",
            "thread_archived_at": "2026-05-27T16:20:47+09:00",
            "last_workorder_id": "workorder-1",
        }
        queue_by_id = {
            "workorder-1": {
                "id": "workorder-1",
                "status": "completed",
            }
        }

        with patch.object(
            control_plane,
            "read_codex_thread_record",
            return_value={
                "id": "session-1",
                "archived": 0,
                "title": "route2048 worker",
                "preview": "",
            },
        ):
            evaluation = control_plane.classify_worker_lifecycle(
                worker,
                queue_by_id=queue_by_id,
                recent_thread_records=[],
                semantic_judgments={},
            )

        self.assertEqual(evaluation["action"], "archive_thread")
        self.assertTrue(evaluation["archive_candidate"])
        self.assertEqual(evaluation["reason"], "worker is already retired")

    def test_apply_cleanup_records_registry_archive_only_after_db_archive(self) -> None:
        worker = {
            "session_id": "session-1",
            "status": "retired_after_reflected_commit",
            "retired_at": "2026-05-27T16:20:47+09:00",
            "thread_archived_at": "stale",
            "last_workorder_id": "workorder-1",
        }
        workers = {"workers": [worker]}
        queue = [{"id": "workorder-1", "status": "completed"}]
        evaluations = [
            {
                "action": "archive_thread",
                "archive_candidate": True,
                "session_id": "session-1",
                "workorder_id": "workorder-1",
                "reason": "worker is already retired",
            }
        ]

        with patch.object(
            control_plane,
            "archive_codex_thread",
            return_value={"ok": False, "archived": False, "reason": "thread record missing"},
        ):
            result = control_plane.apply_worker_lifecycle_cleanup(
                queue,
                workers,
                evaluations,
                max_archives=1,
            )

        self.assertEqual(result["applied_count"], 1)
        self.assertNotIn("thread_archived_at", worker)
        self.assertEqual(worker["thread_archive_error"], "thread record missing")

    def test_archived_needs_user_legacy_item_is_requeued_for_revalidation(self) -> None:
        queue = [
            {
                "id": "workorder-1",
                "kind": "legacy_finding_import",
                "needs_user": True,
                "next_action": "ask_user",
                "recommendation": "ask_user",
                "status": "needs_user",
            }
        ]
        worker = {
            "last_workorder_id": "workorder-1",
            "session_id": "session-1",
            "status": control_plane.WORKER_WAITING_STATUS,
            "waiting_workorder_id": "workorder-1",
        }

        with patch.object(
            control_plane,
            "read_codex_thread_record",
            return_value={"id": "session-1", "archived": 1, "title": "archived worker"},
        ):
            evaluation = control_plane.classify_worker_lifecycle(
                worker,
                queue_by_id={"workorder-1": queue[0]},
                recent_thread_records=[],
                semantic_judgments={},
            )

        self.assertEqual(evaluation["action"], "retire_manual_archive")
        self.assertEqual(evaluation["queue_revalidate_status"], "pending")

        with patch.object(
            control_plane,
            "archive_codex_thread",
            return_value={"ok": True, "archived": True, "already_archived": True},
        ):
            result = control_plane.apply_worker_lifecycle_cleanup(
                queue,
                {"workers": [worker]},
                [evaluation],
                max_archives=1,
            )

        self.assertEqual(result["applied_count"], 1)
        self.assertEqual(queue[0]["status"], "pending")
        self.assertFalse(queue[0]["needs_user"])
        self.assertEqual(queue[0]["next_action"], "requeue_investigation")
        self.assertEqual(queue[0]["decision_freshness_status"], "stale_archived_worker_requeued")
        self.assertEqual(worker["status"], control_plane.MANUAL_ARCHIVE_RETIRE_STATUS)

    def test_archived_needs_user_items_are_not_operator_approval_candidates(self) -> None:
        queue = [
            {
                "id": "archived-workorder",
                "kind": "legacy_finding_import",
                "needs_user": True,
                "owner_area": "main",
                "session_id": "archived-session",
                "status": "needs_user",
                "title": "stale archived item",
            },
            {
                "id": "live-workorder",
                "kind": "legacy_finding_import",
                "needs_user": True,
                "owner_area": "main",
                "session_id": "live-session",
                "status": "needs_user",
                "title": "current item",
            },
        ]

        def fake_record(session_id: str) -> dict[str, object]:
            return {"id": session_id, "archived": 1 if session_id == "archived-session" else 0}

        with patch.object(control_plane, "read_codex_thread_record", side_effect=fake_record):
            candidates = control_plane.approval_candidate_items(queue, [])

        self.assertEqual([candidate["id"] for candidate in candidates], ["live-workorder"])

    def test_semantic_result_update_can_override_archived_waiting_thread(self) -> None:
        item = {
            "id": "workorder-1",
            "kind": "legacy_finding_import",
            "needs_user": True,
            "status": "needs_user",
        }
        worker = {
            "last_workorder_id": "workorder-1",
            "session_id": "session-1",
            "status": control_plane.WORKER_WAITING_STATUS,
            "waiting_workorder_id": "workorder-1",
        }

        with patch.object(
            control_plane,
            "read_codex_thread_record",
            return_value={"id": "session-1", "archived": 1, "title": "archived worker"},
        ):
            evaluation = control_plane.classify_worker_lifecycle(
                worker,
                queue_by_id={"workorder-1": item},
                recent_thread_records=[],
                semantic_judgments={
                    "session-1": {
                        "action": "request_result_update",
                        "confidence": 1.0,
                        "reason_ja": "実装済みだが result JSON が古い",
                    }
                },
            )

        self.assertEqual(evaluation["action"], "keep")
        self.assertFalse(evaluation["archive_candidate"])
        self.assertEqual(evaluation["semantic_cleanup"]["action"], "request_result_update")

    def test_queue_freshness_cleanup_handles_archived_thread_without_worker_registry(self) -> None:
        queue = [
            {
                "id": "legacy-workorder",
                "kind": "legacy_finding_import",
                "needs_user": True,
                "next_action": "ask_user",
                "recommendation": "ask_user",
                "session_id": "archived-session",
                "status": "needs_user",
                "title": "stale legacy decision",
            },
            {
                "id": "diagnostic-workorder",
                "kind": "deploy_runtime_diagnostic",
                "needs_user": True,
                "next_action": "ask_user",
                "recommendation": "ask_user",
                "session_id": "archived-session",
                "status": "needs_user",
                "title": "stale diagnostic decision",
            },
        ]

        with patch.object(
            control_plane,
            "read_codex_thread_record",
            return_value={"id": "archived-session", "archived": 1},
        ):
            result = control_plane.reconcile_stale_decision_queue_items(queue)

        self.assertTrue(result["mutated"])
        self.assertEqual(result["requeued_count"], 1)
        self.assertEqual(result["close_candidate_count"], 1)
        self.assertEqual(queue[0]["status"], "pending")
        self.assertFalse(queue[0]["needs_user"])
        self.assertEqual(queue[0]["next_action"], "requeue_investigation")
        self.assertEqual(queue[1]["status"], "close_candidate")
        self.assertFalse(queue[1]["needs_user"])
        self.assertEqual(queue[1]["next_action"], "close_candidate")


if __name__ == "__main__":
    unittest.main()
