# Task 2 Report: Raw Background Validation and Single-Call Generation

## Status

DONE

## RED evidence

Command:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers -v
```

Observed before production implementation:

```text
Ran 90 tests in 1.250s
FAILED (failures=2, errors=2)
```

Expected gaps were observed: `background_validation.py` did not exist, generated metadata had no `background_validation`, a changed contract checksum did not stop provider calls, and a contract-validation failure returned success after provider generation. The documentation RED test separately failed because the Skill did not state single-call or retry-approval authority.

## GREEN evidence

Command:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers tests.test_end_to_end -v
```

Observed after implementation:

```text
Ran 101 tests in 5.010s
OK
```

Additional check:

```text
rtk git diff --check
```

Completed with no errors.

## Changed files

- `skills/generating-image-assets/scripts/background_validation.py` (new)
- `skills/generating-image-assets/scripts/generate_assets.py`
- `skills/generating-image-assets/scripts/plan_contract.py`
- `skills/generating-image-assets/SKILL.md`
- `tests/test_asset_pipeline.py`
- `tests/test_image_providers.py`
- `tests/test_end_to_end.py` (updates the existing generation fixture to satisfy the new consumed contract)
- `tests/fixtures/assets/nonuniform-key-background.png` (new)
- `tests/fixtures/assets/key-color-subject-conflict.png` (new)

## Self-review

- The validator converts a copy to RGB and never mutates provider pixels.
- Background analysis uses Lab Delta E, all borders/corners, and a four-neighbor boundary flood.
- Prompt, reference, contract, and raw checksums are verified/bound before completed publication.
- Contract validation is duplicated locally through the generator's public contract module; no sibling Skill import or runtime path was added.
- The successful path defaults to one provider call. Validation failure cannot spend a retry and publishes no completed raw artifact. `--max-attempts` is limited and documented as explicit provider-transport retry authority.
- Existing descriptor-relative, no-follow destination publication and rollback remain in place; failures persist redacted messages only.

## Risks / follow-up boundary

- Disconnected key-color islands are deliberately classified as `subject_color_conflict`. Explicit safe-hole handling belongs to Task 3 and must not weaken this raw-validation gate implicitly.
- The local consumer validates the fields used by generation and the exact top-level Task 1 shape. Task 4 may centralize additional orchestration-level schema parity without introducing sibling imports.

## Review remediation (2026-07-13)

### RED evidence

Focused command covering the five review findings:

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetGenerationTests.test_consumer_rejects_malformed_task1_contract_evidence tests.test_asset_pipeline.AssetGenerationTests.test_duplicate_prompt_or_contract_records_stop_before_provider tests.test_asset_pipeline.AssetGenerationTests.test_nearly_all_key_color_with_one_speck_is_ambiguous tests.test_asset_pipeline.AssetGenerationTests.test_provider_uses_checksum_verified_snapshots_after_source_swap tests.test_asset_pipeline.AssetGenerationTests.test_attempt_accounting_is_persisted_before_each_call_and_attributed -v
```

Observed before remediation:

```text
Ran 5 tests in 0.112s
FAILED (failures=12)
```

Failures proved that malformed candidate evidence and duplicate records reached the provider, a one-pixel subject passed validation, mutable crop bytes reached the provider after replacement, and both attempts were observed durably as attempt zero.

### GREEN evidence

Focused generation suite after remediation:

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetGenerationTests -v
Ran 26 tests
OK
```

Covering suite command:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers tests.test_end_to_end tests.test_contracts tests.test_skill_layout -v
```

The first covering run found one executable-bit integration failure for the new CLI script; `background_validation.py` was corrected to executable and the covering suite was rerun for final evidence.

Final observed result:

```text
Ran 130 tests in 4.914s
OK
```

### Review fixes

- Duplicated the complete Task 1 closed-contract semantics locally: exact palette and candidate evidence fields, unique complete palette, one selected candidate matching `selected_color`, typed unique risks, identity-bound paths, checksum forms, decisions, and numeric bounds.
- Replaced consumer pathname reads with component-wise `openat`/`O_NOFOLLOW` regular-file reads. Prompt and crop bytes are checksum-verified during preflight and copied into the same-filesystem transaction before provider invocation, so later leaf replacement or ancestor/symlink swaps cannot change provider inputs.
- Added a minimum foreground area and connected-component criterion; nearly-all-key images with a speck fail `ambiguous_boundary`.
- Persisted the current per-asset attempt count before every provider call, retained correct failing-asset attribution, and made interrupted pending records resumable without duplication.
- Rejects duplicate prompt and background-contract records rather than choosing the last record.

## Second review remediation (2026-07-13)

### RED evidence

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetGenerationTests.test_retry_requires_fresh_mode_matching_bounded_authorization tests.test_asset_pipeline.AssetGenerationTests.test_automatic_retry_budget_is_consumed_cumulatively_across_resume -v
Ran 2 tests in 0.069s
FAILED (failures=5)
```

The public CLI spent calls for missing, wrong-actor, stale, and replayed authority, and did not persist authorization consumption.

### GREEN evidence

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers tests.test_end_to_end tests.test_contracts tests.test_skill_layout -v
Ran 134 tests in 4.100s
OK
```

### Fixes

- Added the exact versioned `background_retry_authorization` manifest-output contract. It binds mode/actor, prior cumulative attempts, contract checksum, next candidate/revision, budget, and consumed count. First generation remains one call even when `--max-attempts` is larger. Every authorized retry is consumed and persisted before the call; missing, stale, wrong-actor, duplicate, exhausted, and replayed authority stops before the provider.
- Opened the assets directory component-by-component with `O_NOFOLLOW`. Manifest reads, atomic writes, rollback, transaction creation, staging, promotion, and cleanup are descriptor-relative. Provider crop input is a held descriptor path. A deterministic assets-ancestor swap test proves that the attacker directory receives no manifest, transaction, or output writes.
- Strengthened the Task 1 producer validator and public schema to the consumer's approved bounds, path, risks, evidence, decision, and reason semantics. A shared mutation corpus proves producer/consumer acceptance parity while each Skill remains runtime-isolated.

## Third review remediation (2026-07-13)

The review cases were encoded as public-CLI and contract tests for distinct next candidate/revision/reference binding, split retry budgets, short writes, and parse-time descriptor cleanup.

Final covering evidence:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers tests.test_end_to_end tests.test_contracts tests.test_skill_layout -v
Ran 137 tests in 4.060s
OK
```

- Background contracts now carry a positive `revision`; initial prompt/contract artifacts are immutable `.r1` paths. Retry authority binds the failed checksum/revision to a distinct next candidate and a checksum-verified next contract/prompt revision. Successful retry metadata records the consumed r2 contract.
- Pending retry state binds a stable checksum of the immutable authorization fields. Cumulative attempts must equal initial prior count plus consumed count, allowing a budget of two to split across two invocations and refusing a third.
- Generator and prompt-producer descriptor writes now use progress-checking write-all loops; a forced three-byte short-write test proves complete persistence.
- Assets-fd ownership begins immediately in `run` and is released by its outer `finally`; transaction-open failure removes the descriptor-relative directory before propagating. Parse failure proves the assets descriptor is closed.

## Fourth review remediation (2026-07-13)

Focused regression evidence:

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetGenerationTests.test_transaction_setup_failures_close_preopened_destination_descriptors tests.test_asset_pipeline.AssetGenerationTests.test_transaction_write_failure_closes_new_file_descriptor tests.test_asset_pipeline.AssetGenerationTests.test_failed_generation_publishes_checksum_bound_closed_failure_artifact tests.test_asset_pipeline.AssetGenerationTests.test_pending_attempt_without_matching_failure_cannot_retry tests.test_asset_pipeline.AssetGenerationTests.test_generation_lock_serializes_concurrent_runs_to_one_provider_call -v
Ran 5 tests in 0.067s
OK
```

- Provider exhaustion and background validation failure now publish a closed-schema, redacted, immutable `raw_generation_failure` artifact and checksum-bound manifest output. Retry authority must name that exact attempt artifact and checksum; an arbitrary pending attempt cannot authorize provider work.
- A descriptor-relative, `O_NOFOLLOW`, `flock`-protected assets lock serializes manifest inspection through generation. Two concurrent budget-one invocations make exactly one provider call.
- Transaction directory creation/open failures close all preopened destination descriptors. Every descriptor-backed transaction write now closes in `finally`, including injected write failure.

Final covering evidence after correcting split-budget validation to retain the initial immutable failure binding:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers tests.test_end_to_end tests.test_contracts tests.test_skill_layout
Ran 142 tests in 4.091s
OK
```

## Fifth review remediation (2026-07-13)

RED evidence showed four absent/duplicate/conflicting/non-completed failure-output cases still reached the provider, while injected failure-artifact write and fsync faults left an immutable partial file that blocked later publication.

GREEN focused evidence:

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetGenerationTests.test_retry_requires_exactly_one_matching_completed_failure_output tests.test_asset_pipeline.AssetGenerationTests.test_retry_failure_artifact_validator_is_closed_and_typed tests.test_asset_pipeline.AssetGenerationTests.test_failure_publication_rolls_back_only_its_created_inode tests.test_asset_pipeline.AssetGenerationTests.test_failure_publication_does_not_unlink_racing_victim tests.test_asset_pipeline.AssetGenerationTests.test_generation_lock_rejects_non_regular_entries -v
Ran 5 tests in 0.124s
OK
```

- Retry authority now requires exactly one completed manifest failure output matching both its immutable path and checksum. Missing, duplicate, path/checksum conflict, and non-completed evidence stop before provider work; fully distinct later attempt history remains valid for split budgets.
- The failure artifact validator is closed and typed: positive non-boolean attempt/revision integers, full lowercase SHA-256 values, exact producer failure-code enum, redacted details, and exact screen, asset, contract path/checksum/revision, candidate, and attempt bindings.
- This review initially used identity-checked rollback for partial failure artifacts; the final transactional-authority review below supersedes that design with unique, never-deleted untrusted orphans.
- The fd-relative `O_NOFOLLOW` generation lock is verified as a regular file with `fstat` before `flock`.

Final covering evidence:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers tests.test_end_to_end tests.test_contracts tests.test_skill_layout
Ran 147 tests in 5.176s
OK
```

## Final transactional-authority remediation (2026-07-13)

Failure candidates now use descriptor-relative `O_EXCL` names containing the cumulative attempt and a 128-bit nonce. No failure-path code unlinks them. A candidate becomes retry authority only through an exact completed `raw_generation_failure` path/checksum record in a successfully committed manifest; unique unreferenced write/fsync or manifest-commit orphans remain untrusted and cannot collide with later publication.

The failure-manifest commit is no longer swallowed. Fault injection proves the error propagates, the durable manifest contains no completed failure record, a later publication chooses a different unique name, a racing replacement is never deleted, and an orphan alone cannot authorize retry.

Final covering evidence:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers tests.test_end_to_end tests.test_contracts tests.test_skill_layout
Ran 148 tests in 6.144s
OK
```

## Automatic failure reconciliation (2026-07-13)

Each provider attempt now commits a closed pending `asset_raw` record containing its positive cumulative attempt, random 128-bit `attempt_id`, and exact derived failure-candidate path before the call. Under the existing assets lock, a later invocation with no authority for that expected candidate reads it with `O_NOFOLLOW`, validates the closed failure artifact and all attempt/contract/candidate/checksum bindings, commits exactly one completed failure output, and returns without provider work. Missing, malformed, path-mismatched, or duplicate pending state fails closed; unrelated unique orphans remain unauthorized.

The manifest-commit fault regression no longer restores the manifest manually: the second invocation reconciles with zero provider calls, then a valid authorization performs exactly one retry.

Final covering evidence:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers tests.test_end_to_end tests.test_contracts tests.test_skill_layout
Ran 149 tests in 6.284s
OK
```

## Exhausted authorization reconciliation (2026-07-13)

Retry authorization validation is split into historical binding validity and spend eligibility. Historical validation permits `consumed_count == additional_attempt_budget` only to explain and reconcile an already-spent pending attempt; normal generation additionally requires remaining budget. A regression proves an r2 validation failure whose authority commit fails is reconciled on the next invocation with zero provider calls even though its budget-one authorization is exhausted, and the following invocation remains blocked from further provider work.

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers tests.test_end_to_end tests.test_contracts tests.test_skill_layout
Ran 150 tests in 5.070s
OK
```
