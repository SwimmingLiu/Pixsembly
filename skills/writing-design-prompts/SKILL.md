---
name: writing-design-prompts
description: Use when product requirements and optional UI reference images must become a validated design brief and bounded per-screen mockup prompts.
---

# Writing Design Prompts

## Overview

Turn business intent into reproducible UI image prompts. Persist the structured brief before rendering prompts; ambiguity is resolved in the brief, never guessed in prompt prose.

## Required workflow

1. Read the requirement and reference metadata. Identify each reference's protected regions.
2. Ask only for missing business-critical meaning: screen purpose, real visible content, visual style with HEX colors, or which reference regions must remain unchanged. Do not invent these answers.
3. Form one brief using exactly the public `design-brief` top-level contract: `schema_version`, `project`, `screens`, `mode`, `references`.
4. Run `python3 scripts/design_prompts.py init requirement.json --project-root <root>`. This validates and writes `.pixsembly/design/brief.json` first.
5. Only after the brief exists, run `python3 scripts/design_prompts.py write-prompts --project-root <root>`. This writes `.pixsembly/design/prompts/<screen-id>.md`.
6. Read every prompt and confirm protected-reference instructions precede creative instructions.

If step 2 finds missing information, stop and ask the concise questions. A partial prompt is not an acceptable substitute.

## Brief contract

| Field | Required meaning |
|---|---|
| `project` | Name, business purpose, and visual style containing six-digit HEX colors |
| `screens` | Safe lowercase IDs plus viewport, business goal, and nonempty `real_content` |
| `mode` | `interactive` or `automatic` |
| `references` | Stable ID, safe project-relative path, and nonempty `protected_regions`; use `["none"]` when explicitly unprotected |

Use concrete, plausible examples such as a person's name, product and quantity, address, delivery time, payment descriptor, and formatted total. Values like `TBD`, `[商品名]`, `Lorem ipsum`, or “示例内容” are not real content.

Validation rejects pixel units (`px`), coordinates, absolute positioning, and explicit grid row/column/layout specifications in any prompt-bound free text. The error names the offending brief field. Viewport metadata remains structural and may contain dimensions.

## Prompt contract

Each prompt is at most 800 characters and has this order:

1. screen identity and business goal;
2. protected reference regions and preservation instructions;
3. real visible content;
4. creative direction with HEX colors and cross-screen consistency.

Describe hierarchy, grouping, emphasis, tone, and relationships. Do not prescribe pixel coordinates, pixel dimensions, or absolute positioning; those directives make the renderer imitate incidental geometry instead of the intended design.

## Quick check

- Brief exists before any prompt.
- Screen IDs match `^[a-z0-9][a-z0-9-]*$`.
- Nonempty `real_content` has no placeholders or invented business meaning.
- Reference protection appears before creative freedom.
- Style uses six-digit HEX colors.
- Prompt length is at most 800 characters.

## Common mistakes

- **Prompting immediately from an incomplete request:** ask only for the missing critical facts.
- **Treating a screenshot as unrestricted inspiration:** name protected regions before creative direction.
- **Using generic sample copy:** put realistic visible values in `screen.real_content`.
- **Specifying pixels:** express visual relationships and priority instead.
