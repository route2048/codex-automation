# Publication Boundary

`codex-automation` can be developed from a private working checkout while a
sanitized public tree is published as the OSS repository.

## Public

- `src/`
- `docs/`
- `skills/`
- `scripts/`
- `tests/`
- `README.md`
- `LICENSE`
- `CONTRIBUTING.md`
- `SECURITY.md`
- `pyproject.toml`
- `MANIFEST.public.json`

## Private

- `apps/`
- `reports/`
- `.archive/`
- `.mirrors/`
- `.worktrees/`
- notification state
- worker state
- real queue, workorder, approval, and result files
- real deploy, provider, Gmail, or Codex thread identifiers

## Export

Build and inspect a public tree:

```bash
python3 scripts/build_public_export.py --output .public-export/codex-automation --overwrite
```

The export is intentionally allowlist-based. Do not publish directly from the
private working checkout unless the private paths above have been removed from
the branch and history.
