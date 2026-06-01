# Secret Scan Env Key Mentions

## Goal

Fix the route2048 control-plane auto-commit blocker where a safe test assertion mentioning `AUTH0_CLIENT_SECRET` as a key name was treated like a secret.

## Implementation

- Split auto-commit secret scanning into value patterns and sensitive environment key assignment patterns.
- Kept hard blocking for obvious secret values such as private keys, OpenAI/Stripe style keys, and GitHub PATs.
- Added sensitive-key assignment detection for lines like `AUTH0_CLIENT_SECRET=...`, `"AUTH0_CLIENT_SECRET": ...`, and `export AWS_SECRET_ACCESS_KEY=...`.
- Allowed plain key-name mentions such as `assert "AUTH0_CLIENT_SECRET" not in script`.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/tests/test_worker_archive_sync.py`
- `apps/route2048/reports/2026/06/01/165817-secret-scan-env-key-mentions.md`

## Verification

- `python3 -m unittest apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_secret_scan_allows_sensitive_env_key_name_assertion apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_secret_scan_blocks_sensitive_env_assignment apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_secret_scan_blocks_openai_secret_value apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_secret_scan_allows_openai_env_key_name_placeholder`
- `python3 -m unittest apps.route2048.tests.test_worker_archive_sync`
- Scanned the current unstaged diff for `tests/contract/deploy/test_auth0_admin_access_contract.py` with the updated helper; no blocking secret hit was reported.
- `python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --operator-json --json --dry-run`

## Results

- Focused tests passed.
- Full `test_worker_archive_sync` passed: 50 tests.
- The current heartbeat dry-run now reports planned canonical auto-commit groups instead of stopping on the `AUTH0_CLIENT_SECRET` key-name assertion.

## Open Issues

- This change does not commit the current canonical route2048 product dirty files. The next real heartbeat can handle them through the normal auto-commit lane.
- Gmail OAuth remains a separate credential issue.

## Resume Instructions

Run the normal control-plane heartbeat. Expected behavior: canonical auto-commit should no longer skip `tests/contract/deploy/test_auth0_admin_access_contract.py` solely because it asserts that `AUTH0_CLIENT_SECRET` is not present.
