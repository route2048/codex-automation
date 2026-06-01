# Contributing

Thanks for helping improve `codex-automation`.

## Development Loop

1. Run `python3 -m pytest` before changing behavior.
2. Add or update focused tests for control-plane state changes.
3. Keep target writes under `.codex-automation/` unless a workorder and
   autonomy profile explicitly allow target source edits.
4. Do not add model overrides to Codex CLI invocations.
5. Do not make push, deploy, destructive, auth, payment, secret, dependency, or
   database-schema behavior automatic without an approval package.

## Useful Checks

```bash
python3 -m pytest
python3 -m compileall -q src scripts skills/codex-automation-setup/scripts
python3 scripts/run_target_smoke.py --fixture simple-server --profile observe
```

For compatibility work against an existing control plane:

```bash
PYTHONPATH=src python3 -m codex_automation import-automation <target> <existing-root> --json
PYTHONPATH=src python3 -m codex_automation evaluate-parity <target> --json
```
