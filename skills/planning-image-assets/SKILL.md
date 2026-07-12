---
name: planning-image-assets
description: Use when confirmed UI mockups must be reviewed for complex visual elements that should become standalone image assets.
---

# Planning Image Assets

## Overview

Turn confirmed mockups into a reviewable asset plan. Ordinary interface structure stays UI; only visually complex elements become image candidates. Explicit user include/exclude directives are authoritative.

This skill owns planning, review, bbox/path validation, source verification, and reference cropping only. It does not write generation prompts, call image providers, generate assets, or post-process transparency. It is self-contained and does not import sibling skills.

## Selection contract

For every AI candidate, apply this order:

1. User-forbidden: exclude, regardless of AI confidence.
2. User-required: propose, even if normally recreated with UI, text, or SVG.
3. Otherwise propose only complex illustrations, photos, logos, textures, or decorative/glass objects.
4. Exclude cards, shells, backgrounds, buttons, navigation, live charts, and other ordinary UI.

Record both selected and excluded decisions. A user exclusion must remain an auditable `excluded_by_user` decision with history even when the AI candidate list omitted that ID; it must not become a generatable asset. Never silently discard a user directive.

## Workflow

Use the script relative to this `SKILL.md`:

```bash
python3 <skill-dir>/scripts/asset_plan.py init \
  --project-root /path/to/project --project-name acme \
  --screen dashboard=/absolute/path/to/confirmed-dashboard.png

python3 <skill-dir>/scripts/asset_plan.py propose \
  --project-root /path/to/project --candidates /path/to/candidates.json \
  --include acme-logo --exclude analytics-chart

python3 <skill-dir>/scripts/asset_plan.py review \
  --project-root /path/to/project --confirm acme-logo --confirm glass-hero

python3 <skill-dir>/scripts/asset_plan.py crop-refs \
  --project-root /path/to/project
```

`import` is an alias for `propose`. The durable outputs are `.pixsembly/assets/assets-plan.json`, `.pixsembly/assets/assets-review.md`, and confirmed reference crops under `.pixsembly/assets/refs/`.

## Reference crop boundary

Crop only confirmed candidates with valid bounding boxes. Before cropping, verify the original absolute source path, dimensions, and SHA-256 checksum recorded at initialization. A crop is visual evidence for later reconstruction, never a final asset and never a substitute for generation. Do not copy full source mockups into `.pixsembly/`.

Resolve the crop destination and its parents before writing. If any symlink would place it outside the resolved `.pixsembly` root, stop without creating directories or files.

## Quick reference

| Decision | Result |
|---|---|
| Explicit include | Propose with `user_required` |
| Explicit exclude | Record `excluded_by_user` |
| Complex visual | Propose for review |
| Ordinary UI/live data | Record `excluded_ordinary_ui` |
| Proposed/rejected item | Do not crop |
| Changed source | Stop; do not crop |

## Common mistakes

- Shipping screenshot crops as assets: crops are reference-only.
- Treating AI proposals as stronger than user intent: user directives always win.
- Splitting ordinary cards or charts: keep them live, responsive UI.
- Inventing ad-hoc output files or commands: use the canonical script and `.pixsembly` handoff.
- Continuing into prompts or generation: hand the reviewed plan to the next specialist.
