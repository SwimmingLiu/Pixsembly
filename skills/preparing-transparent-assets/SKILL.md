---
name: preparing-transparent-assets
description: Use when approved Pixsembly raw image assets need deterministic transparency cleanup or opaque pass-through before frontend binding.
---

# Preparing Transparent Assets

## Overview

Prepare raw PNGs only from the approved, revisioned background contract and its
passed raw-output validation. The core rule is boundary evidence over visual
guessing: matching subject colors and white details are not removal signals.

## Required workflow

1. Confirm `.pixsembly/assets/manifest.json` has the persisted approval tuple and
   one immutable background contract record for each key-color asset. The raw
   metadata validation must be `passed` and bind the current raw checksum,
   contract checksum, contract revision, screen, and asset. Missing, failed, or
   stale evidence stops the complete batch before publication.
2. Preview the complete batch with `prepare-assets --dry-run`.
3. Run `prepare-assets`. The command validates every raw checksum, strategy,
   destination, and conflict before processing. Raw files are opened without
   following either parent or leaf symlinks. The batch is then published
   transactionally with cleanup covering manifest reads, directory creation,
   descriptor opening, staging, promotion, and manifest replacement. Every
   destination descriptor is registered for cleanup before its first conflict
   check, including leaves created after batch preflight.
   Decoded dimensions must fit the fixed pixel budget before pixel allocation.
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
| `key_color` | Approved revisioned background contract plus passed raw validation | Flood from qualifying four-edge pixels, feather only the reached boundary-connected band, preserve isolated matching subject pixels, contract, despill, trim/pad |
| `white_to_alpha` | Exact fields: intent, mode, threshold, feather, contraction, padding | Remove only edge-connected near-white background, then contract/trim/pad |
| `opaque` | `needs_transparency: false` | Byte-for-byte PNG pass-through; never add alpha |

Strategy objects are exact schemas, not option bags. Transparent numeric fields
are required bounded integers, and `key_color.despill` is a required boolean.
Opaque accepts only `needs_transparency` and `mode`; key colors, thresholds,
padding, or other transparency options are contradictory and rejected.

## Common mistakes

- Never select `white_to_alpha` because corners look white. It must already be
  the approved plan mode.
- Never globally delete white pixels; internal highlights and white subject
  details must remain opaque.
- Never tune thresholds by eye during the run or overwrite raw/prepared files.
- Never remove all matching key-color pixels globally. Internal isolated colors
  survive; a hole is removed only when connected to the outer background.
- Core connectivity uses only the removal threshold. Feather pixels never propagate;
  only the local band adjacent to reached core pixels is softened.
- Never accept a matching checksum as permission to follow a raw-file symlink or
  read from another `.pixsembly` subtree.
- Do not invoke image providers or import sibling skills from this stage.
