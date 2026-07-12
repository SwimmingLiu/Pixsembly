---
name: preparing-transparent-assets
description: Use when approved Pixsembly raw image assets need deterministic transparency cleanup or opaque pass-through before frontend binding.
---

# Preparing Transparent Assets

## Overview

Prepare raw PNGs only according to each approved `background_strategy`. The core
rule is explicit strategy over visual guessing: white subject details are not a
signal to remove white.

## Required workflow

1. Confirm `.pixsembly/assets/manifest.json` has the persisted approval tuple and
   each confirmed plan asset has one explicit strategy.
2. Preview the complete batch with `prepare-assets --dry-run`.
3. Run `prepare-assets`. The command validates every raw checksum, strategy,
   destination, and conflict before processing, then publishes the batch
   transactionally.
4. Inspect the PNG and adjacent `.png.json` under
   `.pixsembly/assets/prepared/<screen-id>/`. Prepared paths are immutable.

```bash
python3 skills/preparing-transparent-assets/scripts/prepare_image_asset.py \
  prepare-assets --project-root "$PWD" --dry-run
python3 skills/preparing-transparent-assets/scripts/prepare_image_asset.py \
  prepare-assets --project-root "$PWD"
```

## Strategy reference

| Mode | Required intent | Processing |
|---|---|---|
| `key_color` | `needs_transparency: true`, explicit `color` | Distance key, feather, optional despill, alpha contraction, trim/pad |
| `white_to_alpha` | `needs_transparency: true`, explicitly approved | Remove only edge-connected near-white background, then contract/trim/pad |
| `opaque` | `needs_transparency: false` | Byte-for-byte PNG pass-through; never add alpha |

For transparent modes, `threshold`, `feather`, `edge_contract`, and `padding` are
bounded deterministic integers. `key_color` also accepts boolean `despill`.

## Common mistakes

- Never select `white_to_alpha` because corners look white. It must already be
  the approved plan mode.
- Never globally delete white pixels; internal highlights and white subject
  details must remain opaque.
- Never tune thresholds by eye during the run or overwrite raw/prepared files.
- Do not invoke image providers or import sibling skills from this stage.
