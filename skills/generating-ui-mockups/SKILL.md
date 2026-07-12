---
name: generating-ui-mockups
description: Use when approved per-screen design prompts need complete UI mockup images, provider metadata, or a visually consistent multi-screen set.
---

# Generating UI Mockups

## Overview

Generate complete-screen mockups from approved prompt files. Persist every image and its provider metadata under `.pixsembly/`; for a multi-screen set, preserve visual continuity by generating screens serially.

## Required workflow

1. Confirm every requested screen has an approved prompt at `.pixsembly/design/prompts/<screen-id>.md`.
2. Invoke this skill's `scripts/ask_draw.sh generate-set` once with screens in the intended order.
3. Keep continuity enabled. The command waits for each screen to finish, then supplies that output as an additional reference to the next screen.
4. Inspect `.pixsembly/design/mockups/<screen-id>/<revision>.png` and its adjacent `.png.json` metadata.
5. Use `.pixsembly/design/manifest.json` as the durable handoff and pause for approval in interactive mode.

Never launch screens concurrently: shared prose alone does not preserve exact sidebar, typography, color, and component treatment. Do not place reproducibility inputs in `/tmp`.

## Command

```bash
skills/generating-ui-mockups/scripts/ask_draw.sh generate-set \
  --project-root "$PWD" \
  --screen dashboard \
  --screen settings \
  --revision 1 \
  --model gpt-image-2
```

Add `--ref <path>` for user-provided or approved set references. The generator carries each newly generated screen forward automatically. Use `--no-continuity` only when screens intentionally have unrelated visual systems.

## Quick reference

| Need | Action |
|---|---|
| Right Code routing | Configure `OPENAI_SUB_BASE_URL` and `OPENAI_SUB_KEY`; aliases route automatically |
| Gemini image model | Use `--model nano-banana-v2` |
| Reproduce a result | Read the adjacent `.png.json` provider/model/prompt/reference metadata |
| Resume workflow | Read `.pixsembly/design/manifest.json`, not conversation history |

## Common mistakes

- Starting all generations together: later screens cannot reference the first result.
- Calling provider scripts elsewhere in the repository: this skill is self-contained; use only its own `scripts/` directory.
- Printing provider failures directly: the bundled generator redacts configured secrets as `******`.
- Overwriting a prior image: increment the revision instead.
