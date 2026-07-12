---
name: generating-image-assets
description: Use when confirmed Pixsembly asset prompts and approved reference crops need immutable raw provider outputs before asset post-processing.
---

# Generating Image Assets

## Overview

Generate only confirmed plan assets. This skill binds every raw result to its
prompt, reference crop, provider, model, and checksums; raw generation never
performs transparency conversion or other image cleanup.

## Required workflow

1. Require an approved `.pixsembly/assets/manifest.json` and confirmed entries in
   `.pixsembly/assets/assets-plan.json`.
2. Preview the complete batch with `--dry-run`. Verify that each request uses its
   asset-specific crop, never the full mockup.
3. Run `generate-assets`. The command validates every path and conflict before
   provider calls and stages the whole batch before promotion.
4. Inspect `.pixsembly/assets/raw/<screen-id>/<asset-id>.png` and adjacent
   `.png.json`. A raw path is immutable; change the plan/revision contract rather
   than overwriting it.
5. Hand `generated_raw` artifacts to a separate post-processing skill.

```bash
python3 skills/generating-image-assets/scripts/generate_assets.py generate-assets \
  --project-root "$PWD" --model gpt-image-2 --dry-run
python3 skills/generating-image-assets/scripts/generate_assets.py generate-assets \
  --project-root "$PWD" --model gpt-image-2 --max-attempts 2
```

Failures are bounded to three attempts and persisted in the manifest with provider
details redacted. Never paste credentials into command arguments or logs.
