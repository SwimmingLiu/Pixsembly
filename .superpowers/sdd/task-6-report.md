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

## Concern

The current planning contract communicates opaque full-bleed intent through the asset category (`full_bleed` and supported aliases); it has no dedicated transparency field. The renderer intentionally does not infer opacity from provider settings or import planning internals. If the public asset-plan schema later adds an explicit render-mode field, that field should replace category-based routing in a separately tested contract change.
