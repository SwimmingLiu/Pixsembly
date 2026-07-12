# Task 6 report: `writing-asset-prompts`

## Outcome

Implemented a self-contained asset-prompt skill, renderer CLI, transparent/opaque templates, deterministic tests, and behavior fixtures. `write-prompts` consumes confirmed `assets-plan.json` entries after persisted manifest approval plus reference-crop paths, writes `.pixsembly/assets/prompts/<screen-id>/<asset-id>.md`, and updates only `asset_prompt` output records in `.pixsembly/assets/manifest.json`. It imports no sibling skill and contains no provider, image-generation, or background-processing logic.

## TDD evidence

- RED command: `rtk python3 -m unittest tests.test_asset_pipeline.AssetPromptTests -v`.
- Observed: `setUpClass` failed with `FileNotFoundError` because `skills/writing-asset-prompts/scripts/asset_prompts.py` did not exist. This was the intended missing-feature failure before production files were created.
- GREEN focused command: `rtk python3 -m unittest tests.test_asset_pipeline tests.test_skill_layout -v`.
- Observed: 23 tests passed.

Tests require confirmed-only selection, one file per confirmed asset, opaque full-bleed routing without key-color text, transparent routing with a flat key color, internal-white preservation, the exact anti-fringe sentence, strict persisted approval, immutable batch preflight, plan immutability, manifest checksums, and excluded generation/provider responsibilities.

## Behavior evidence

The fresh no-skill response is preserved verbatim in `tests/skill_behavior/writing-asset-prompts/baseline.md`. It was semantically compliant: it isolated the subject, supplied a flat key color, preserved opaque white highlights and etched stars, and prohibited spill/fringe/halo artifacts. The anticipated complete-UI, missing-key-color, and internal-white-removal failures are therefore recorded as N/A rather than fabricated.

The actual baseline gap was the absent durable tool contract: no persisted plan/approval validation, confirmed-only batch selection, immutable atomic prompt files, opaque full-bleed routing, or manifest checksum records.

The fresh skill-loaded response is preserved in `tests/skill_behavior/writing-asset-prompts/with-skill.md`. It isolates only the orb, preserves its white internal details, uses a removable flat key color, and includes the exact anti-fringe sentence. Deterministic tests cover the persisted workflow because the pressure scenario contains no physical `.pixsembly` workspace.

## Contract and safety

- Plan top-level fields, screen/asset shapes, slugs, review states, crop paths, crop existence, and strict manifest approval are preflighted before writes.
- Interactive mode requires `approved_by: user`; automatic mode requires `approved_by: automation`.
- Existing prompt content is immutable: identical reruns are allowed, while a differing file aborts the full batch before any prompt or manifest write.
- Prompt and manifest writes use same-directory temporary files and atomic replacement.
- The approved plan remains byte-for-byte unchanged.
- Transparent prompts preserve legitimate internal white highlights and subject details while prohibiting key-color edge contamination.
- Opaque full-bleed prompts contain no key-color or transparency-removal instructions.
- Task 5's planning-stage status remains unchanged; approval authority is read exclusively from the strict assets-manifest tuple.

## Verification

- `rtk python3 -m py_compile skills/writing-asset-prompts/scripts/asset_prompts.py` — PASS.
- `rtk python3 -m unittest tests.test_asset_pipeline tests.test_skill_layout -v` — 23 tests PASS.
- `rtk python3 -m unittest discover -s tests -q` — 144 tests PASS.
- `rtk git diff --check` — PASS.

## Interface compatibility follow-up

Aligned the Task 6 consumer exactly with Task 5's accepted public semantics. A shared ten-case compatibility matrix loads both validators in tests and asserts identical accept/reject outcomes for optional `candidate_decisions`, empty histories, coordinate-only and optional-purpose bboxes, arbitrary nonempty directives, multiline text, absolute source paths, unsupported screen keys, and missing bbox coordinates. Production remains self-contained and imports no sibling skill.

The consumer now mirrors Task 5's screen subset/required-field rules, requires absolute `source_image`, accepts optional `candidate_decisions`, permits empty history arrays, treats bbox `purpose` as optional while requiring all four integer coordinates, and validates directives as arbitrary nonempty text. Prompt interpolation safely flattens Task 5-compatible multiline labels.

Rollback cleanup now snapshots pre-transaction directories and removes only empty directories created by the current transaction. A failure regression verifies that a pre-existing empty prompt directory and the manifest remain byte-for-byte/presence unchanged.

Follow-up RED reproduced seven Task 5/Task 6 semantic mismatches and deletion of the pre-existing empty directory. Follow-up verification:

- `rtk python3 -m unittest tests.test_asset_pipeline.AssetPromptTests -q` — 12 tests PASS.
- `rtk python3 -m unittest tests.test_asset_pipeline tests.test_skill_layout -q` — 29 tests PASS.
- `rtk python3 -m unittest discover -s tests -q` — 150 tests PASS.
- `rtk python3 -m py_compile skills/writing-asset-prompts/scripts/asset_prompts.py` — PASS.
- `rtk git diff --check` — PASS.

## Concern

The current planning contract communicates opaque full-bleed intent through the asset category (`full_bleed` and supported aliases); it has no dedicated transparency field. The renderer intentionally does not infer opacity from provider settings or import planning internals. If the public asset-plan schema later adds an explicit render-mode field, that field should replace category-based routing in a separately tested contract change.

## Review-fix cycle

Addressed all Task 6 review findings with fresh RED/GREEN tests:

- Local plan validation now enforces the full Task 5/public contract without sibling imports: exact top-level, screen, asset, storage, history, candidate-decision, and bbox keys; required fields; safe slugs/paths; SHA-256 checksums; integer dimensions/rounds/bounds; supported directives/statuses; and duplicate screen/asset/decision rejection. Eight malformed nested cases prove that neither prompt files nor the manifest change.
- Prompt publication is now transactional. The renderer preflights immutable destinations, stages every new prompt under an assets-local transaction directory, promotes atomically, then atomically replaces the manifest. Rollback tracks destinations before promotion, removes all newly promoted files even when failure is reported after the later promotion succeeded, restores the exact prior manifest bytes even when failure occurs after manifest replacement, and removes transaction/empty prompt directories.
- Every existing manifest output is validated as an object with required typed `kind`/`status` and safe optional relative path/SHA-256 checksum before any dictionary access or write.

Review-fix RED evidence showed all eight malformed plans were accepted, non-object outputs either crashed or passed, the promotion helper did not exist, and manifest failure left prompts behind. A strengthened second RED reproduced a failure reported after the second prompt had already been promoted.

Review-fix verification:

- `rtk python3 -m unittest tests.test_asset_pipeline.AssetPromptTests -v` — 10 tests PASS.
- `rtk python3 -m unittest tests.test_asset_pipeline tests.test_skill_layout -q` — 27 tests PASS.
- `rtk python3 -m unittest discover -s tests -q` — 148 tests PASS.
- `rtk python3 -m py_compile skills/writing-asset-prompts/scripts/asset_prompts.py` — PASS.
- `rtk git diff --check` — PASS.
