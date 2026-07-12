---
name: validating-ui-ir
description: Use when persisted Pixsembly UI IR must be checked before frontend generation or routed back to extraction.
---

# Validating UI IR

## Overview

Validate the persisted screen IR as immutable evidence. Produce one complete report; never edit, repair, normalize, or replace the source IR.

## Required workflow

1. Read the persisted `.pixsembly/ui-ir/screens/<screen-id>.json` and the public UI IR schema. Treat the source artifact as immutable.
2. Run the standalone validator:

```bash
python3 skills/validating-ui-ir/scripts/validate_ui_ir.py \
  --project-root "$PWD" \
  --ui-ir ".pixsembly/ui-ir/screens/home.json" \
  --screen-id home
```

3. Inspect `.pixsembly/ui-ir/validation/<screen-id>.json`. A zero exit means `valid: true`; a nonzero exit means the report contains every detected error.
4. When invalid, route the report to `extracting-ui-ir`. Preserve each `{code, message, path, retryable, owner_stage}` entry and the source checksum. Do not invent a corrected design.

## Validation boundary

- Resolve persisted evidence paths beneath `<project-root>/.pixsembly` with no-follow traversal. Check schema version and closed recursive shapes, reserved payloads, IDs, token references, bounds, ordered non-overlapping breakpoints, component relationships, interactions, exact evidence sets, file existence, and checksums.
- Report independent failures together instead of stopping at the first semantic error.
- Do not mutate or auto-correct UI IR, assets, source evidence, or upstream manifests.
- Do not import code or contracts from sibling skills.
- Do not overwrite an existing validation report. A new validation attempt requires a new lifecycle revision outside this validator.
