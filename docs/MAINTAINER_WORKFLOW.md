# Maintainer Workflow

`codex-automation` can be developed from a private working checkout while the
public repository is built from an allowlisted export.

## Public Release Loop

1. Develop the public Rust app under `crates/`, public `docs/`, `skills/`,
   `.github/workflows/`, `scripts/install.sh`, `scripts/install-skill.sh`,
   `scripts/setup.py`, and fixture data.
2. Keep runtime state, generated app-state artifacts, generated control
   workspaces, reports, archives, and worker worktrees out of the public tree.
3. Run the public test and export gates:

```bash
cargo test --workspace
python3 scripts/build_public_export.py --output .public-export/codex-automation --overwrite
python3 scripts/build_public_export.py --output .public-export/codex-automation --check-only
```

4. Publish from `.public-export/codex-automation` or from an orphan public
   branch with only manifest-allowed files. The source-only export manifest and
   export builder must not be included in the public tree.

Do not push a private working checkout or its history directly to a public
GitHub repository.

## Updating a Target

Keep the source checkout separate from the thin Codex App workspace. The binary
is the runtime, while the setup skill is the user-facing entrypoint:

```bash
curl -fsSL https://github.com/route2048/codex-automation/releases/latest/download/install-skill.sh | sh
codex-automation --version
codex-automation target list --json
codex-automation init <target-path-or-git-url> --workspace ./codex-automation-control --profile balanced --json
```

Add `--prompt-language en --final-response-language ja --result-summary-language ja`
when verifying the default Japanese user-facing output contract.

Run `init` only for a new target registration. For an already registered target,
refresh the setup skill and run `skills/codex-automation-setup/scripts/update.py`
or `codex-automation update --check --json`.

Manual target updates can use the lower-level commands:

```bash
codex-automation workspace init ./codex-automation-control
codex-automation target add my-app --repo ./target-repo --workspace ./codex-automation-control
codex-automation target pack my-app --json
codex-automation worker add my-app --from-file ./codex-automation-control/workers/repo-maintainer.toml
codex-automation worker add my-app --from-file ./codex-automation-control/workers/ops-analyst.toml
codex-automation worker add my-app --from-file ./codex-automation-control/workers/release-manager.toml
codex-automation worker add my-app --from-file ./codex-automation-control/workers/security-auditor.toml
codex-automation paths --workspace ./codex-automation-control --json
codex-automation heartbeat run my-app --json
codex-automation db doctor --json
```

The init command initializes or reuses the thin control workspace, registers
the target in SQLite, writes `targets/<id>.toml`, loads the default runnable
workers, generates a target pack, creates a Codex App runner handoff package,
prints a control-plane thread handoff for the setup skill, and keeps worktrees,
logs, and DB state in the OS app data directory. Runner handoffs point workers
at the shared target worktree, not the canonical target repo. The binary must
not launch detached or headless Codex processes.

Record worker results through the CLI:

```bash
codex-automation result submit <target-id> --workorder-id <id> --status fixed --summary "..." --next-action no_action
```

Reset a local install during verification with:

```bash
codex-automation uninstall --workspace ./codex-automation-control --json
codex-automation uninstall --remove-app-state --remove-skills --remove-control-workspace --workspace ./codex-automation-control --yes --json
```

The release workflow builds GitHub Release archives for macOS, Linux, and
Windows, plus `codex-automation-setup-skill.tar.gz` and `install-skill.sh`.
`scripts/install-skill.sh` installs the setup skill; `scripts/install.sh`
installs only the binary runtime.

After a release, validate the public update path with a temporary
`CODEX_HOME`, the released setup skill, and:

```bash
python3 <temp-codex-home>/skills/codex-automation-setup/scripts/update.py --check --json
```
