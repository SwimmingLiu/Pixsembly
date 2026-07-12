---
name: generating-frontend
description: Use when a validated Pixsembly UI IR must become frontend source in an authorized React, Vue, or empty static HTML target, including visual-correction iterations.
---

# Generating Frontend

## Overview

Generate semantic, responsive source from validated UI IR while preserving framework conventions and user-owned files. React, Vue, and HTML are internal adapters—not separate skills or choices to expose unnecessarily.

## Workflow

1. Confirm the target directory is authorized and the UI IR passed validation. Never rewrite the source IR.
2. Run `scripts/generate_frontend.py <ir.json> <target>`. It detects React or Vue from `package.json`; an empty target alone falls back to HTML.
3. Ask for an adapter only when detection is ambiguous or a deliberate explicit override is required. Do not propose React when Vue is detected.
4. Pass visual correction JSON with `--corrections`; apply it during generation without editing IR.
5. Inspect `.pixsembly/frontend/generation-report.json`. Stop on conflicts. Use `--overwrite` only after the user explicitly authorizes replacing those listed unowned files.

## Quick Reference

| Situation | Action |
|---|---|
| One detected framework | Generate with it automatically |
| React and Vue both detected | Stop and request one explicit choice |
| Empty target | Generate static HTML |
| Non-empty unknown target | Stop; never assume HTML |
| Exact leading Pixsembly ownership header | Regenerate and report updated path |
| Existing unowned file differs | Report conflict; preserve it |

See [references/adapter-contract.md](references/adapter-contract.md) for output paths and correction shape.

## Common Mistakes

- Exposing internal adapters as skills or asking about a stack already established by dependencies.
- Treating normal flow or grid components as absolutely positioned. Absolute positioning is reserved for explicitly layered IR assets.
- Copying mockup crops instead of using `asset_bindings[].prepared_path`.
- Editing validated IR to satisfy corrections; corrections are a separate overlay.
- Treating marker text anywhere in a file as ownership; only the exact file-type-specific leading header counts.
