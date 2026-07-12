---
name: using-pixsembly
description: Use when a user requests an end-to-end Pixsembly workflow, asks to continue or resume a project containing `.pixsembly`, or enters the Pixsembly pipeline at an arbitrary stage.
---

# Using Pixsembly

## Principle

Treat `.pixsembly/` manifests as the only workflow memory. Run `scripts/pixsembly_state.py next <project-root>`, perform its single action, persist the specialist result, then reevaluate. Never infer completed work from conversation history and never overwrite user code without authorization.

## Ordered stages

| Order | Persisted stage | Specialist action |
|---:|---|---|
| 1 | design prompts | `writing-design-prompts` |
| 2 | UI mockups | `generating-ui-mockups` |
| gate | mockup approval | user approval or recorded automation approval |
| 3 | asset plan | `planning-image-assets` |
| gate | asset-plan approval | user approval or recorded automation approval |
| 4 | asset prompts | `writing-asset-prompts` |
| 5 | raw assets | `generating-image-assets` |
| 6 | prepared assets | `preparing-transparent-assets` |
| 7 | UI IR | `extracting-ui-ir` |
| 8 | IR validation | `validating-ui-ir` |
| 9 | frontend | `generating-frontend` |
| 10 | visual verification | `verifying-visual-fidelity` |

Failed verification routes its persisted correction file back to `generating-frontend`.

## Rules

- At `request_mockup_approval` or `request_asset_plan_approval`, stop at that gate. Interactive mode requires explicit user approval. If the user explicitly chose automatic mode, use `automatic`; it must record `approved_by: automation`, never `user`.
- Load exactly one next specialist skill named by the state command. Approval requests and completion load none. Do not load sibling specialists speculatively.
- For arbitrary-stage entry, require that stage's versioned inputs, create or validate its manifest, run only its owner, and mark affected downstream manifests stale. Do not fabricate missing prerequisites.
- Resume from the earliest incomplete or stale manifest. Preserve artifacts and failure history.
- Automatic mode still stops for missing inputs, destructive overwrite, unresolved ambiguity, unsafe transparency, or repeated failure.
