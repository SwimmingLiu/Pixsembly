---
name: pixsembly-cut
description: Use when a confirmed UI mockup or design screenshot needs complex visual elements separated into standalone image assets for later high-fidelity HTML/CSS reconstruction.
---

# Pixsembly Cut

## Overview

Use this skill for Pixsembly stage 2: turning an existing design image into a reviewed asset split plan, prompt files, generated asset images, and a Markdown summary. The goal is not to preserve each element's original page position in the generated asset image. Each generated asset should contain only the extracted element itself.

This skill is self-contained. Resolve `scripts/pixsembly_assets.py` relative to this `SKILL.md`, not relative to the user's project root.

## When To Use

Use this when the user already has one or more UI design images and wants to:

- identify which visual elements should become standalone image assets;
- run human review before generation;
- choose key-color backgrounds for assets that need transparency;
- generate image prompts from a reviewed plan;
- place all workflow files under `.pixsembly/assets/`.

Do not use this for the first-stage UI mockup ideation flow, or for final HTML/CSS page reconstruction. Those are separate Pixsembly stages.

## Core Rules

- Store all persistent outputs under `.pixsembly/assets/`.
- Do not persist a full source image copy under `.pixsembly/`.
- Keep source images at their original user-provided path; they are only referenced by metadata.
- Use `.pixsembly/assets/assets-plan.json` as the source of truth.
- Use `.pixsembly/assets/assets-review.md` for human review.
- Do not paste the raw `.pixsembly/assets/assets-review.md` body to the user. Present proposed split elements as a numbered list with id, label, category, bbox, transparency/key-color choice, and reason.
- Use `source_bbox` only for reference cropping, review localization, and later reconstruction hints.
- Generated asset images must contain only the split element body, not the element at its original canvas position.
- Default final assets go to `.pixsembly/assets/generated/<screen-id>/<asset-id>.png`.
- Avoid `#ffffff` as a key-color background candidate because UI images often contain white.

## Workflow

1. Analyze the source design image and propose asset candidates.
2. Import candidates into the Pixsembly plan.
3. Ask the user to review, confirm, reject, or revise candidates using the numbered list printed by the import command.
4. Repeat candidate review until the required split elements are confirmed.
5. Crop reference images for confirmed assets.
6. Write generation prompts and the asset summary.
7. Run generation in dry-run first; run real generation only after the user approves.
8. Keep the Markdown summary updated.

## Candidate JSON

`scripts/pixsembly_assets.py import-candidates` expects this shape:

```json
{
  "screen_id": "home",
  "assets": [
    {
      "id": "hero-illustration",
      "label": "Hero illustration",
      "category": "complex_illustration",
      "source_bbox": {"x": 100, "y": 120, "width": 420, "height": 260},
      "rationale": "Complex visual that is better regenerated as an image asset.",
      "background_strategy": {
        "needs_transparency": true,
        "mode": "key_color",
        "color": "#ff00ff",
        "reason": "Magenta is absent from the subject."
      },
      "subject": "A glass analytics cluster with soft highlights."
    }
  ]
}
```

## Commands

Initialize a Pixsembly asset workspace:

```bash
<skill-dir>/scripts/pixsembly_assets.py init \
  --project-root /path/to/user-project \
  --project-name demo \
  --screen home=/absolute/path/to/home.png
```

Import candidates:

```bash
<skill-dir>/scripts/pixsembly_assets.py import-candidates \
  --project-root /path/to/user-project \
  --candidates /path/to/candidates.json
```

Apply human review decisions:

```bash
<skill-dir>/scripts/pixsembly_assets.py review \
  --project-root /path/to/user-project \
  --confirm hero-illustration
```

Generate reference crops, prompts, and a dry-run generation report:

```bash
<skill-dir>/scripts/pixsembly_assets.py crop-refs --project-root /path/to/user-project
<skill-dir>/scripts/pixsembly_assets.py write-prompts --project-root /path/to/user-project
<skill-dir>/scripts/pixsembly_assets.py generate --project-root /path/to/user-project --dry-run
```

When running from a loaded skill, `<skill-dir>` is the directory containing this `SKILL.md`. The bundled helper scripts are:

- `scripts/pixsembly_assets.py`
- `scripts/ask_draw.sh`
- `scripts/generate_image.py`
- `scripts/image_providers.py`
- `scripts/prepare_image_asset.py`

## Background Color Guidance

Only assets needing transparency need a key-color background. Opaque full-bleed backgrounds should stay opaque.

Choose a key color absent from the element's theme colors:

- use `#000000` if black is absent;
- use `#00ff00` if green is absent;
- use `#ff00ff` if magenta/pink/red are absent;
- avoid `#ffffff` by default.

## Expected Outputs

After a normal reviewed dry run, expect:

- `.pixsembly/project.json`
- `.pixsembly/assets/assets-plan.json`
- `.pixsembly/assets/assets-review.md`
- `.pixsembly/assets/refs/<screen-id>/<asset-id>-crop.png`
- `.pixsembly/assets/asset-prompts/<screen-id>/<asset-id>.md`
- `.pixsembly/assets/reports/assets-summary.md`

No `.pixsembly/source/` directory should be created.

## Common Mistakes

- Do not crop source regions and use those crops as final page assets. Crops are references for generation and review.
- Do not force every asset through transparency processing. Background images and other opaque assets can remain opaque.
- Do not accept unsafe IDs or paths. Screen IDs and asset IDs should be ASCII slugs.
- Do not run real generation before the review plan is confirmed; use `--dry-run` first.
