# Task 9 Report: `extracting-ui-ir`

## Result

Implemented the UI IR authoring skill and standalone writer. The stage emits only versioned, framework-neutral screen IR at `.pixsembly/ui-ir/screens/<screen-id>.json`.

## Delivered

- Semantic component-tree authoring with globally unique stable IDs.
- Required viewport, breakpoint, responsive-rule, design-token, interaction, confidence, and source-evidence fields.
- One-to-one prepared asset bindings checked against confirmed plan entries and completed prepared manifest records.
- Confirmed mockup evidence aligned with the actual design manifest `{path, sha256}` contract.
- Absolute layout restricted to true layer types; normal page, section, list, grid, card, and text structure stays in flow/flex/grid.
- Exact candidate envelope that rejects framework code and validation-stage correction fields.
- Standalone local contract checks with no sibling imports.
- Confined immutable atomic no-clobber publication, including temporary cleanup, destination races, and symlink escapes.
- Skill behavior baseline and with-skill scenario documenting the framework-code and missing-asset-ID baseline failures.

## TDD evidence

RED: `rtk python3 -m unittest tests.test_ui_ir.UiIrWriterTests -v` failed because `write_ui_ir.py` did not exist.

GREEN:

- `rtk python3 -m unittest tests.test_ui_ir tests.test_skill_layout -v` — 15 tests passed.
- `rtk python3 -m unittest discover -s tests -v` — full suite passed with exit code 0.
- `rtk git diff --check` — passed.

## Review resolution

Independent review identified fabricated upstream fixture shapes and nested-contract gaps. The implementation now accepts the real reviewed asset-plan state, real design mockup output records, and real prepared-assets manifest lifecycle state. It also rejects malformed viewport/tokens/breakpoints, unknown responsive references, semantic-node absolute-position escapes, parent-directory symlink writes, and publish races.

## Concerns

None known within Task 9 scope. Validation-stage visual correction and frontend generation remain intentionally out of scope.

## Follow-up hardening

The writer now requires completed, orchestrator-approved assets state with mode-matched provenance; enforces closed recursive IR shapes and reserved/executable-content rejection; validates normalized stable token, breakpoint, interaction, binding, and evidence semantics; applies source-backed true-layer policy to base and responsive layouts; and publishes through held `O_NOFOLLOW` directory descriptors with descriptor-relative temporary creation, no-clobber linking, rollback, and parent-swap resistance.

Reserved-field filtering now uses exact field names/patterns so legitimate IDs such as `prefix` and `fixed-header`, plus normal visible “fix” prose, remain valid. Recursive string scanning rejects unmistakable validation/visual-diff instruction payloads and React/JSX/CSS source. Prepared-asset evidence is an exact one-per-bound-asset set. Rollback records the writer link's device/inode and removes it only while ownership still matches, preserving a competitor replacement.

Final race hardening captures the staged file's device/inode with `fstat` before publication and requires the descriptor-relative destination stat to match after linking. A link-to-stat competitor replacement is reported as an ownership conflict, is never adopted or deleted, and the writer-owned temporary is removed. Payload signatures also cover colon-free validation/visual-diff instructions, correction instructions, `React.createElement`, JS/TS arrow declarations, and multi-property CSS declarations while retaining ordinary visible text.
