# Task 10 Report: validating-ui-ir

## Scope

Implemented a self-contained UI IR validator and skill. The validator consumes the public UI IR schema and mirrors the persisted Task 9 contract locally without importing sibling code.

## TDD evidence

- RED: `python3 -m unittest tests.test_ui_ir.UiIrValidationTests -v` failed because `validate_ui_ir.py` did not exist.
- GREEN: focused validation tests pass after implementation.

## Behavior

- Aggregates schema, ID, token, asset, bounds, breakpoint, interaction, relationship, checksum, and recursive closed-shape failures.
- Resolves Task 9 evidence paths beneath `.pixsembly` using no-follow descriptor traversal and verifies the actual mockup/prepared bytes.
- Mirrors Task 9 layer evidence, exact mockup/prepared evidence sets, and recursive reserved key/string payload rejection.
- Preserves the source IR byte-for-byte and records its SHA-256 checksum.
- Writes an atomic, immutable, project-confined validation report with descriptor-based symlink and race defenses.
- Returns zero only for a valid report and routes every semantic error to `extracting-ui-ir`.

## Verification

- `python3 -m unittest tests.test_ui_ir.UiIrValidationTests -v`: 8 passed.
- `python3 -m unittest tests.test_ui_ir tests.test_skill_layout -v`: 33 passed.
- `python3 -m unittest discover -s tests`: 211 passed.
- `python3 -m py_compile skills/validating-ui-ir/scripts/validate_ui_ir.py`: passed.
- `git diff --check`: passed.
