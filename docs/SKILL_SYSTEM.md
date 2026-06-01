# Skill System

`codex-automation` treats skills as reusable worker operating manuals.

The setup entrypoint is `skills/codex-automation-setup/`. It bootstraps this
tool and hands ongoing work to the control plane.

Initial built-in skill lanes:

- `codex-automation-setup`: install, update, doctor, initialize target repos.
- `repo-discovery`: inspect a target repo and produce findings.
- `code-maintenance`: perform small approved source, test, and docs fixes.
- `test-runner`: run target-local verification commands.
- `log-analysis`: parse logs and propose root-cause investigations.
- `legacy-revalidation`: re-check imported legacy findings without edits.
- `release-planning`: inspect staging release readiness behind approval gates.
- `deploy`: prepare deploy workorders behind approval gates.

Skills are selected by config. Worker prompts should include only the relevant
skill names and the workorder result path.

Bootstrap also generates target-local skills under
`.codex-automation/generated/skills/`. Those generated skills are not meant to
be perfect on the first pass; they are the first target-specific operating
manual that a controller can refine after reading `CONFIG_DESIGN_PROMPT.md`.

When an existing control plane is imported, generated skills should treat
`existing_automation_import.json` as historical operating context, not as an
instruction to blindly preserve old behavior.

Parity evaluation is intentionally conservative. It distinguishes covered
generated behavior from unsupported imported capabilities. Codex worker session
execution, approval packages, legacy revalidation, and release planning are now
first-class runtime capabilities, while production deploy and push remain
approval-gated.

Generated worker prompts must always name the exact `result_path`. Controllers
should treat a valid result file as authoritative even when a runner reservation
was not recorded.
