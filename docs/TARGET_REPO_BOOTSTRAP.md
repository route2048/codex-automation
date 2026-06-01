# Target Repo Bootstrap

Bootstrap creates target-local automation state:

```text
target-repo/
└── .codex-automation/
    ├── config.yaml
    ├── CONTROL_PLANE.md
    ├── queue.jsonl
    ├── state.json
    ├── workorders/
    ├── results/
    ├── approvals/
    │   ├── approvals.json
    │   └── packages/
    ├── reports/
    ├── workers/
    │   ├── registry.json
    │   └── runs/
    └── generated/
        ├── CONFIG_DESIGN_PROMPT.md
        ├── PACK_SUMMARY.md
        ├── config.proposal.json
        ├── lanes.json
        ├── policy.json
        ├── existing_automation_import.json
        └── skills/
```

`existing_automation_import.json` exists only when an operator imports a prior
control plane.

After import, `config.proposal.json` receives an `existing_automation` overlay
with imported capabilities, dominant owner areas, worker lanes, queue states,
and decision pressure. `evaluate-parity` compares that import with generated
lanes and policy.

The scanner reads common repo contracts such as `README.md`, `AGENTS.md`,
`pyproject.toml`, `package.json`, source directories, and test directories.

The controller writes `config.yaml` as strict JSON-compatible YAML. This keeps the
runtime dependency-free while preserving the public file name expected by the
future YAML config format.

Bootstrap success means:

- Config exists and validates.
- Controller handoff prompt exists.
- Queue exists.
- One read-only discovery workorder exists.
- Approval, worker, and generated pack directories exist.
- The target source tree was not modified outside `.codex-automation/`.
