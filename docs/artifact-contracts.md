# Pixsembly artifact contracts

Pixsembly stages communicate only through versioned files. Public JSON Schema contracts live in `schemas/`; skill scripts never import scripts from sibling skills.

| Contract | Canonical schema | Typical location | Producer | Consumer |
|---|---|---|---|---|
| Stage manifest | `schemas/manifest.schema.json` | `.pixsembly/<stage>/manifest.json` | Every stage | `using-pixsembly` |
| Design brief | `schemas/design-brief.schema.json` | `.pixsembly/design/brief.json` | `writing-design-prompts` | design pipeline |
| Asset plan | `schemas/assets-plan.schema.json` | `.pixsembly/assets/assets-plan.json` | `planning-image-assets` | asset prompt/generation pipeline |
| Background contract | `schemas/background-contract.schema.json` | `.pixsembly/assets/background-contracts/<screen-id>/<asset-id>.r<revision>.json` | `writing-asset-prompts` | raw generation and local transparency preparation |
| Raw background validation | embedded closed `background_validation` record | `.pixsembly/assets/raw/<screen-id>/<asset-id>.png.json` | `generating-image-assets` | `using-pixsembly` and `preparing-transparent-assets` |
| UI IR | `schemas/ui-ir.schema.json` | `.pixsembly/ui-ir/screens/<screen-id>.json` | `extracting-ui-ir` | validator and frontend generator |

All public contracts use schema version `1.0`. Manifests record stage, status, mode, revision, inputs, outputs, and approval. Paths must remain within the project root; checksums use `sha256:<hex>` and make stale or modified inputs detectable.

## Approval contract

The design and asset stages are gates. Interactive mode accepts only `approval.required: true`, `status: approved`, and `approved_by: user`. Explicit automatic mode accepts the same tuple only with `approved_by: automation`. Pending, mismatched, missing, or unnecessary approval values do not cross a gate.

A failed `raw_background_validation` never authorizes preparation. Interactive mode returns `request_background_retry_approval`; retry requires a checksum-bound `background_retry_authorization` recorded by the user. Automatic mode may route back to generation only for an approved automation authorization with an explicit positive `additional_attempt_budget` and `consumed_count` below that budget. Missing, mismatched, or exhausted authority stops.

Raw border color measurements use CIE76 over sRGB and accept finite Delta E values from `0` through the conservative gamut ceiling `300.0`. This is separate from background-contract candidate distance evidence, whose public range remains `0..200`.

## Transparent asset chain

For a transparent asset, the approved prompt, immutable background contract, unchanged raw PNG, adjacent raw metadata, prepared PNG, frontend, and verification state form one checksum-linked chain. The raw metadata binds `background_validation` to the raw, prompt, and contract checksums. Missing, malformed, stale, unsafe-path, or checksum-mismatched links are not reusable. Contract drift marks raw and prepared asset records stale and propagates staleness through UI IR, frontend, and verification manifests.

## Artifact ownership

`.pixsembly/` is generated workflow state and may be recreated. Original source mockups stay at user-provided paths; manifests store references and checksums. Generated assets normally go to `assets/generated/<screen>/`. Frontend generation creates new files atomically and overwrites only files whose recorded checksum proves Pixsembly ownership.

Visual verification writes each immutable run below `.pixsembly/verification/runs/<run-id>/`, including comparison metrics, a report, and optional versioned corrections. Consumers reject unsupported versions, unsafe paths, missing files, and checksum mismatches.

## Validation

Run `python3 scripts/verify_plugin.py` to validate the installation surface. Run `python3 -m unittest discover -s tests -v` for producer-consumer compatibility, invalid-input, workflow, image-fixture, adapter, and visual-loop behavior.
