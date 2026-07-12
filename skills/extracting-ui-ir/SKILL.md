---
name: extracting-ui-ir
description: Use when a confirmed Pixsembly mockup and prepared asset plan must become framework-neutral UI intermediate representation before validation or frontend generation.
---

# Extracting UI IR

## Overview

Author one semantic, framework-neutral screen description from confirmed visual evidence. Extraction records intended structure and constraints; it does not generate React, Vue, HTML, CSS, or validation-stage corrections.

## Required workflow

1. Read the orchestrator-approved, completed design and assets manifests, reviewed asset plan, completed prepared-asset records, and confirmed mockup evidence. Approval provenance must match interactive or automatic mode. Treat these persisted inputs as authoritative; do not repair or reinterpret upstream decisions.
2. Author a candidate JSON object using [the UI IR authoring contract](references/ui-ir-authoring.md). Use stable lowercase IDs, explicit tokens, viewport and breakpoint constraints, semantic component hierarchy, interactions, confidence, and source evidence.
3. Keep ordinary sections, cards, lists, text, controls, and grids in flow or grid layout. Use absolute positioning only for a layered/decorative node type or a strict `layer: true` node backed by a prepared asset binding and source evidence. The same rule applies to responsive layout changes.
4. Bind every asset component by `asset_id` to the exact prepared path and checksum recorded by the assets manifest. Do not bind proposed, rejected, raw, reference-crop, or generated-but-unprepared files.
5. Run the standalone writer. It validates strict upstream contracts locally, adds `schema_version`, and atomically creates an immutable screen artifact.

```bash
python3 skills/extracting-ui-ir/scripts/write_ui_ir.py \
  --project-root "$PWD" \
  --candidate candidate.json \
  --screen-id home
```

Output: `.pixsembly/ui-ir/screens/<screen-id>.json`.

## Boundaries

- Use only the closed shapes in the authoring contract. Unknown recursive fields and executable/framework/CSS/JSX/validation/fix content are rejected.
- Do not emit framework or styling source code.
- Do not import contracts or helpers from sibling skills.
- Do not perform validation-stage visual corrections, breakpoint tuning, or implementation fixes during extraction.
- Do not overwrite an existing screen IR. A changed confirmed input requires a new lifecycle revision outside this writer.
