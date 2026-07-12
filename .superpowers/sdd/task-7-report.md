# Task 7 report: generating-image-assets

## Outcome

Implemented a standalone raw asset-generation skill with its own provider adapter.
It consumes only confirmed assets with approved prompt records and per-asset crops,
preflights the whole batch, confines all paths under `.pixsembly`, stages all raw
artifacts transactionally, refuses overwrites, bounds retries, redacts persisted
provider failures, and never performs image post-processing.

## TDD evidence

- Honest baseline recorded before implementation in
  `tests/skill_behavior/generating-image-assets/baseline.md`.
- RED: `python3 -m unittest tests.test_asset_pipeline.AssetGenerationTests -v`
  failed with `FileNotFoundError` because `generate_assets.py` did not exist.
- GREEN focused: 6 asset-generation tests passed.
- Required combined: 40 tests passed before removal of inherited duplicate cases.
- Full suite: 161 tests passed before removal of inherited duplicate cases.

## Self-review

- Removed generic module-name collision by loading this skill's local provider
  modules under private names; full test discovery can coexist with mockup modules.
- Tightened approval to explicit interactive user approval.
- Validated prompt checksums, recorded reference/output checksums, and rejected
  unsafe manifest paths and symlink escapes before provider calls.
- Confirmed no sibling-skill import and no chroma/alpha/post-processing command.

## Verification

- `python3 -m py_compile` passed for all three scripts.
- `git diff --check` passed.
- Focused: 6 tests passed.
- Full suite: 156 tests passed.

## Findings remediation

- Durable `generating` manifest records are written before each provider call and
  replaced by `generated_raw` or a redacted `failed` record.
- Interactive and automatic approval provenance are validated independently;
  manifest version, status, mode, revision, and container types are enforced.
- All post-start exceptions enter one redacted failure path with no chained CLI
  traceback.
- Destination directories are opened with `O_DIRECTORY|O_NOFOLLOW` before provider
  work and publication uses `dir_fd`-relative `os.replace`, retaining the verified
  directory identity across symlink swaps.
- The Task 4 provider registry and adapters were copied into this skill and used
  through a local facade; unknown providers are rejected and reference crops are
  supplied through provider-specific request implementations.
- Fresh remediation verification: 8 focused tests and 158 full-suite tests passed;
  script compilation and diff checks passed.

## Completion audit

Added Task 5/Task 7 valid-invalid plan acceptance fixtures, injected staging,
metadata/serialization, promotion, and manifest-update failures, plus a symlink
swap after destination preopen. Each failure is asserted redacted and free of raw
or metadata partials; the swap test proves publication remains on the preopened
directory inode. The matrix exposed missing screen dimension validation and overly
broad fault mocks; both were corrected. Fresh results: 11 focused and 161 full
tests passed, with a clean diff check.

## Final contract and publication audit

Vendored the exact Task 5 plan validator and Task 1 manifest validator into the
skill (no sibling runtime imports). Raw publication now uses hard-link
create-if-absent against preopened directory descriptors, preventing a late leaf
race from overwriting user data. Added a dedicated final-manifest commit hook and
proved rollback plus redacted failure persistence. Fresh verification: 13 focused
tests and 163 full-suite tests passed; diff check passed.

## Descriptor-only rollback audit

Promoted leaves are now tracked exclusively as `(destination_fd, leaf_name)` and
rollback uses `os.unlink(..., dir_fd=fd)`. A combined directory swap plus final
manifest failure proves raw and metadata are removed from the originally opened
inode while an external same-name sentinel remains untouched. Failure metadata
now reports observed provider attempts (one in the regression), not configured
maximum attempts. Fresh verification: 14 focused and 164 full tests passed.
