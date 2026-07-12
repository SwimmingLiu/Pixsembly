---
name: using-pixsembly
description: Use when a user requests an end-to-end Pixsembly workflow, asks to continue or resume a project containing `.pixsembly`, or enters the Pixsembly pipeline at an arbitrary stage.
---

# Using Pixsembly

## Principle

Treat `.pixsembly/` manifests as the only workflow memory. Run `scripts/pixsembly_state.py next <project-root>`, perform its single action, persist the specialist result, then reevaluate. Never infer completed work from conversation history and never overwrite user code without authorization.

## Ordered stages

| Order | Output `kind` | Specialist action |
|---:|---|---|
| 1 | `design_prompt` | `writing-design-prompts` |
| 2 | `ui_mockup` | `generating-ui-mockups` |
| gate | mockup approval | user approval or recorded automation approval |
| 3 | `asset_plan` | `planning-image-assets` |
| gate | asset-plan approval | user approval or recorded automation approval |
| 4 | `asset_prompt` | `writing-asset-prompts` |
| 4a | `background_contract` (transparent assets) | `writing-asset-prompts` |
| 5 | `raw_asset` + passed `raw_background_validation` | `generating-image-assets` |
| 6 | `prepared_asset` | `preparing-transparent-assets` |
| 7 | `ui_ir` | `extracting-ui-ir` |
| 8 | `ui_ir_validation` | `validating-ui-ir` |
| 9 | `frontend_source` | `generating-frontend` |
| 10 | verification report | `verifying-visual-fidelity` |

Failed verification routes its persisted correction file back to `generating-frontend`.

## Rules

- At `request_mockup_approval` or `request_asset_plan_approval`, stop at that gate. Interactive mode requires explicit user approval. If the user explicitly chose automatic mode, use `automatic`; it records `approved_by: automation`, never `user`, and returns approval-only/load-none. Run a separate `next` command afterward.
- Cross either gate only when `approval.required` is `true`, `approval.status` is `approved`, and `approved_by` is `user` in interactive mode or `automation` in automatic mode. A missing, mismatched, pending, or non-required tuple must request approval or return `invalid_state`.
- A typed output is reusable only when its latest record has the expected `kind` and `status: completed`. Failed, stale, or missing output records route to that output's owning specialist.
- Transparent prompts require a checksum-valid immutable `background_contract`. A missing or stale contract routes to `writing-asset-prompts`. Preparation requires adjacent raw metadata whose passed `raw_background_validation` binds the raw, prompt, and contract checksums.
- A failed raw validation never routes to preparation. In interactive mode return `request_background_retry_approval`; resume generation only after recorded user authority. In automatic mode resume generation only when an automation-approved explicit budget remains. Local validation and transparency preparation are not provider generation.
- Contract checksum drift marks the contract, raw validation/raw image, and prepared asset stale, then propagates staleness to UI IR, frontend, and verification.
- Load exactly one next specialist skill named by the state command. Approval requests and completion load none. Do not load sibling specialists speculatively.
- For arbitrary-stage entry, require that stage's versioned inputs, create or validate its manifest, run only its owner, and mark affected downstream manifests stale. Do not fabricate missing prerequisites.
- Resume from the earliest incomplete or stale manifest. Preserve artifacts and failure history.
- Automatic mode still stops for missing inputs, destructive overwrite, unresolved ambiguity, unsafe transparency, or repeated failure.
- Accept `visual_corrections` only at schema version `1.0`, beneath `.pixsembly/verification/runs/`, with a matching checksum when one is recorded.
