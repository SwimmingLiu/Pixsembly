---
name: writing-asset-prompts
description: Use when an approved Pixsembly asset plan and reference crops must become reproducible per-asset image-generation prompts.
---

# Writing Asset Prompts

## Overview

Render only confirmed planned assets into isolated-subject prompts. Treat the plan and crops as immutable inputs; prompts and checksum-bearing manifest output records are the durable handoff.

## Workflow

1. Read `.pixsembly/assets/assets-plan.json` and `.pixsembly/assets/manifest.json`.
2. Stop unless the manifest contains the strict approval tuple for its mode: interactive requires `approved_by: user`; automatic requires `approved_by: automation`. Task 5 retains the plan's planning-stage status; persisted approval authority lives in the manifest.
3. Confirm every confirmed asset's `reference_crop` exists. Proposed and rejected entries never receive prompts.
4. Run:

   ```bash
   python3 scripts/asset_prompts.py write-prompts --project-root <project-root>
   ```

5. Inspect `.pixsembly/assets/prompts/<screen-id>/<asset-id>.md` and the corresponding `asset_prompt` records in `.pixsembly/assets/manifest.json`.

Do not invoke a provider, generate images, remove backgrounds, or import another Pixsembly skill. This stage renders text only.

## Rendering contract

- One prompt per confirmed asset; never combine assets or request a complete UI.
- `full_bleed` assets use the opaque template, retain edge-to-edge composition, and contain no key-color instruction.
- Other confirmed assets use the transparent template with a perfectly flat removable key color absent from the subject.
- Preserve legitimate internal white highlights, lettering, and subject details. White inside the subject is not background.
- Require exactly: `No key-color spill, fringe, halo, glow, matte outline, or color contamination on the subject edges.`
- Require a flat background without shadows, gradients, texture, reflections, floor plane, or lighting variation.
- Reference crops guide generation only; they are never final assets.

## Safety and immutability

Validate the complete plan, approval, crop set, IDs, and paths before writing anything. Prompt files are immutable: an identical rerun is allowed, but different existing content aborts the whole batch. The renderer writes through same-directory temporary files and updates only manifest `outputs`; it never mutates `assets-plan.json`.

## Common mistakes

- Do not say “remove all white”; that destroys glass highlights and intentional white details.
- Do not add transparency instructions to opaque full-bleed images.
- Do not treat conversation approval as persisted approval.
- Do not overwrite a hand-edited prompt.
