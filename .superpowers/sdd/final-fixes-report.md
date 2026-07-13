# Final Frontend Contract Fixes

## Outcome

The frontend generator now consumes only the canonical UI IR screen artifact together with its strict successful validation report and lifecycle manifest. The report and manifest must use the closed public shapes and bind the exact UI IR and validation bytes by checksum. Missing, stale, malformed, mismatched, duplicate, non-regular, or symlinked evidence is rejected before frontend source generation.

Explicit `--overwrite` authorization now replaces a differing unowned regular source file through the same no-follow, descriptor-relative, identity-checked atomic publication path. Without that authorization, differing unowned files remain conflicts. Destination replacement races and symlink ancestors are rejected without overwriting the competing file or writing outside the target.

Each successful generation inherits the UI IR lifecycle mode, records both validated inputs, increments the frontend revision, and publishes immutable checksum-bound source evidence plus a revision manifest under `.pixsembly/frontend/history/<revision>/`. The current `.pixsembly/frontend/manifest.json` points to the latest revision, while previous current manifests are preserved in history.

The Aurora runner and integration tests now snapshot and verify the generated evidence against each command's own revision manifest. The README documents the canonical evidence requirement, overwrite policy, inherited mode, and revision history layout.

## Security Review

- Canonical input enforcement is lexical relative to the authorized target, then all reads are descriptor-relative with `O_NOFOLLOW` and regular-file checks.
- Symlink aliases to canonical UI IR are rejected instead of being normalized into acceptance.
- Validation manifests require exactly one `ui_ir` and one `ui_ir_validation` output; duplicate records cannot collapse through set comparison.
- Frontend publication checks the destination inode immediately before replacement, including authorized overwrites.
- Immutable revision evidence refuses differing replacement.
- The frontend skill remains isolated: it validates the public handoff contract without importing scripts from the sibling UI IR validation skill.

## Verification

- `rtk python3 -m unittest tests.test_frontend_generation tests.test_full_skill_case tests.test_ui_ir tests.test_orchestrator tests.test_visual_fidelity` passed.
- `rtk proxy python3 -m unittest discover -s tests -q` passed. Expected error messages were emitted by negative-path security fixtures.
- `rtk python3 scripts/verify_plugin.py` passed with `Pixsembly plugin verified: 11 skills`.
- `rtk git diff --check` passed.
