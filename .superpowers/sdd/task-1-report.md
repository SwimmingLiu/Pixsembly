# Task 1 Report: Background Contract Schema and Candidate Analysis

## Result

Implemented the immutable background-contract producer and evidence-based fixed-palette key-color selection for `writing-asset-prompts`, scoped to Task 1.

## RED evidence

Command:

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetPromptTests -v
```

Observed before production implementation:

```text
setUpClass (tests.test_asset_pipeline.AssetPromptTests) ... ERROR
FileNotFoundError: .../skills/writing-asset-prompts/scripts/background_contract.py
Ran 0 tests in 0.001s
FAILED (errors=1)
```

The failure was expected: the newly specified selector module and contract implementation did not exist. The focused class load was used to establish RED immediately after adding the Task 1 tests; no production code existed at that point.

## GREEN evidence

Focused command:

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetPromptTests -v
```

Result:

```text
Ran 10 tests in 0.056s
OK
```

Required regression command:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_contracts tests.test_skill_layout -v
```

Result:

```text
Ran 83 tests in 0.612s
OK
```

Additional verification:

```text
rtk python3 -m py_compile skills/writing-asset-prompts/scripts/asset_prompts.py skills/writing-asset-prompts/scripts/background_contract.py
```

Result: exit status 0, no output.

## Changed files

- `schemas/background-contract.schema.json`: strict Draft 2020-12 public contract schema with closed top-level and candidate objects.
- `skills/writing-asset-prompts/scripts/background_contract.py`: dependency-free sRGB-to-Lab/Delta E 1976 analysis, fixed palette, deterministic scoring, hard eligibility gates, structured `no_safe_key_color`.
- `skills/writing-asset-prompts/scripts/asset_prompts.py`: crop analysis, exact selected-color rendering, reference/prompt checksum binding, immutable prompt/contract preflight, combined transactional publication and rollback.
- `skills/writing-asset-prompts/templates/transparent.md`: perceptual-color exclusion and silhouette-separation requirements.
- `skills/writing-asset-prompts/SKILL.md`: background-contract ownership, failure, immutability, and transactional workflow.
- `tests/test_asset_pipeline.py`: contract closure, determinism, white exclusion, crop conflict, hard failure, checksum, immutability, and rollback coverage; reference fixtures now use valid PNGs.
- `tests/fixtures/assets/key-color-selection.png`: pixel fixture containing a green subject region used to prove evidence-based avoidance.

## Self-review

- The candidate palette is exactly green, magenta, cyan, blue, red, and yellow; white and neutral colors are absent.
- Candidate order is deterministic by descending score with fixed-palette position as a stable tie-breaker.
- Unsafe candidates cannot win by score: selection is restricted to candidates passing minimum distance, edge distance, and conflict-ratio hard thresholds.
- Every persisted candidate includes minimum Delta E, edge minimum Delta E, conflict ratio, score, decision, and reason.
- Prompt and contract are staged together and all newly promoted artifacts plus the manifest are rolled back on publication failure.
- Existing differing prompt or contract content aborts before publication; identical reruns remain allowed.
- Opaque assets retain their separate prompt behavior and do not receive key-color contracts.
- The implementation remains local to the owning skill and imports no sibling skill.

## Risks / follow-up boundaries

- Threshold constants and the initial material-risk penalties are deterministic conservative defaults from the approved design; later validator/preparation tasks must consume the immutable values rather than recompute or change selection.
- Background contracts are published but intentionally are not yet consumed by generation/preparation; those are later tasks in the approved plan.
- The exact RED command in the brief names the whole module; the captured RED was the narrower new-test class so that unrelated existing tests did not obscure the missing-module failure. The exact required multi-module GREEN command passed.

## Commit

Created with the requested message: `feat: add evidence-based background contracts`. The final hash is reported to the parent agent alongside this report (embedding a commit's own final hash in its contents is not possible).

## Review-fix cycle

### RED evidence

Focused command:

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetPromptTests.test_write_prompts_publishes_checksum_bound_immutable_contract tests.test_asset_pipeline.AssetPromptTests.test_risk_changes_hard_eligibility_instead_of_only_candidate_scores tests.test_asset_pipeline.AssetPromptTests.test_contract_semantics_reject_duplicate_palette_and_mismatched_selection tests.test_asset_pipeline.AssetPromptTests.test_destination_race_does_not_clobber_or_rollback_owner_file tests.test_asset_pipeline.AssetPromptTests.test_symlinked_plan_manifest_and_crop_are_rejected_without_writes -v
```

Observed before review fixes:

```text
Ran 5 tests in 0.059s
FAILED (failures=4, errors=2)
```

Failures proved: missing `background_contract` manifest output, no risk-dependent eligibility, missing semantic validator, destination overwrite on a leaf race, and followed plan/manifest symlinks.

### GREEN evidence

Required regression command:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_contracts tests.test_skill_layout -v
```

Result:

```text
Ran 88 tests in 0.525s
OK
```

Draft 2020-12 metaschema command:

```text
rtk uvx check-jsonschema --check-metaschema schemas/background-contract.schema.json
```

Result:

```text
ok -- validation done
```

Produced-artifact Draft 2020-12 validation:

```text
rtk uvx check-jsonschema --schemafile schemas/background-contract.schema.json /tmp/pixsembly-task1-schema/.pixsembly/assets/background-contracts/dashboard/glass-orb.json
ok -- validation done
```

Negative validation duplicated `#00ff00` and removed `#ff00ff` from an otherwise produced artifact. The same validator rejected it with both `Too many items match ... expected at most 1` and a missing required palette-member error.

### Review findings resolved

- Added a durable closed/versioned `background_contract` manifest output with canonical path and checksum; identical reruns replace stale records without duplication.
- Artifact creation now uses descriptor-relative `link(2)` with no-clobber semantics through preopened no-follow directories. Rollback compares staged and destination device/inode identities before unlinking, preserving race-created owner files.
- Plan, manifest, crop, and existing artifacts are opened as no-follow regular files; crop analysis and checksums use the same stable bytes. Manifest replacement uses a descriptor-relative temporary file and checks the originally opened manifest identity before replacement; rollback restores only the inode written by this transaction.
- Material risks now increase hard minimum-separation requirements rather than applying only a uniform score penalty. Candidate evidence stores the applied minimum, dominant-color distance, and protected/edge distance; uncertain segmentation produces a terminal `no_safe_key_color` in the regression fixture.
- Schema constraints require all six fixed palette colors exactly once, exactly one selected candidate, and selected-color agreement. Producer semantic validation rejects duplicate colors, selection mismatch, and extra top-level fields before publication; produced contracts pass the same validator.

### Remaining risk assessment

No known Task 1 correctness blocker remains. Later pipeline tasks still need to consume the new manifest record and immutable contract without recomputing selection, as already scoped by the approved design.

## Second review-fix cycle

### RED

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetPromptTests.test_pixsembly_ancestor_symlink_is_rejected tests.test_asset_pipeline.AssetPromptTests.test_failed_validation_closes_descriptors_and_clears_publication_state tests.test_asset_pipeline.AssetPromptTests.test_schema_selected_color_is_exact_palette_enum -v
```

```text
Ran 3 tests in 0.035s
FAILED (failures=2, errors=1)
```

This proved `.pixsembly` ancestor links were followed, validation leaked two descriptors and retained publication state, and `selected_color` lacked an exact palette enum.

### GREEN

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_contracts tests.test_skill_layout -v
```

```text
Ran 93 tests in 0.611s
OK
```

### Fixes and committed coverage

- Project root is opened first, then `.pixsembly` and `assets` are traversed one component at a time with `O_DIRECTORY|O_NOFOLLOW`; path resolution is no longer used for confinement.
- A deterministic ancestor-swap test proves publication remains attached to the originally opened `.pixsembly/assets` inode and never writes through the replacement symlink.
- The outer `finally` now covers every post-root-open operation. Validation, `no_safe_key_color`, schema validation, and transaction-directory creation failures all assert unchanged `/dev/fd` counts and empty publication descriptor state.
- `selected_color` is an exact six-value enum. Committed negative producer/schema tests cover `#123456`, duplicate/missing palette membership, selected-color mismatch, extra fields, and malformed evidence, while a produced artifact is validated positively.
- Draft 2020-12 metaschema and produced/negative artifact validation evidence from the prior cycle remains applicable; the stricter enum was included in the final schema exercised by the 93-test suite.

## Third review-fix cycle

RED command:

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetPromptTests.test_staging_directory_is_on_opened_assets_filesystem tests.test_asset_pipeline.AssetPromptTests.test_real_draft_202012_validator_accepts_produced_and_rejects_negatives -v
```

RED result: `Ran 2 tests`; staging test failed because `promote_artifact` had no transaction-directory descriptor. The real Draft 2020-12 validator test passed independently.

GREEN command:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_contracts tests.test_skill_layout -v
```

GREEN result:

```text
Ran 95 tests in 1.760s
OK
```

Final changes:

- Staging uses a cryptographically unique directory created descriptor-relatively under the already-open `assets_fd`, opened with `O_DIRECTORY|O_NOFOLLOW`. Staged files use `O_CREAT|O_EXCL|O_NOFOLLOW`; promotion links from the transaction fd to destination fd, so source and destination are on the same opened filesystem and `EXDEV` is architecturally excluded. Cleanup unlinks and removes only through those descriptors.
- Committed tests invoke the real `check-jsonschema` Draft 2020-12 validator without skips for a produced contract and duplicate/missing palette, arbitrary selected color, selected mismatch, extra field, and malformed evidence negatives.
- Manifest expected/written inode identities now live only in a per-run context passed to atomic write and rollback helpers. `_EXPECTED_MANIFEST_IDENTITY` and `_MANIFEST_WRITTEN_IDENTITY` module globals were removed.

## Final quality-fix cycle

RED:

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetPromptTests.test_overlapping_workspaces_do_not_cross_close_publication_descriptors tests.test_asset_pipeline.AssetPromptTests.test_transaction_open_failure_removes_created_directory_without_fd_leak -v
```

Result: `Ran 2 tests`, both failed. Overlapping runs cross-cleared module-global directory descriptors, and mkdir-success/open-failure left the transaction directory behind.

GREEN:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_contracts tests.test_skill_layout -v
```

```text
Ran 97 tests in 1.644s
OK
```

`_PUBLICATION_DIR_FDS` is removed. Every directory fd now belongs to an explicit per-run context passed through directory opening, atomic manifest replacement, artifact promotion, rollback, and cleanup. A barrier-controlled two-workspace overlap test proves neither run closes or uses the other's descriptors. Transaction creation now begins inside the protected try/finally, separately tracks mkdir success and directory-fd acquisition, and removes a partially created directory descriptor-relatively when the subsequent `O_NOFOLLOW` open fails; the regression test proves unchanged fd count and no artifacts.
