# Task 4 report: generating-ui-mockups

## Result

- Added the self-contained `generating-ui-mockups` skill and migrated all provider/runtime code into its own `scripts/` directory.
- Added serial `generate-set` orchestration. Screens run in declared order and, by default, each completed image is appended to the next screen's references.
- Persisted revisioned images, adjacent generation metadata, checksums, and design manifest output records under `.pixsembly/`.
- Preserved model aliases, automatic Right Code routing from `OPENAI_SUB_*`, reference handling, provider metadata, and secret redaction.

## TDD evidence

RED command:

```text
rtk python3 -m unittest tests.test_image_providers tests.test_mockup_generation -v
```

Observed failure: canonical `skills/generating-ui-mockups/scripts/image_providers.py` and `generate_image.py` did not exist; all focused tests errored on those missing files.

GREEN focused command:

```text
rtk python3 -m unittest tests.test_image_providers tests.test_mockup_generation tests.test_skill_layout -v
Ran 19 tests ... OK
```

Full command:

```text
rtk python3 -m unittest discover -s tests
Ran 121 tests ... OK
```

## Behavior evidence

The exact fresh-context baseline and with-skill responses are recorded verbatim in `tests/skill_behavior/generating-ui-mockups/`. The baseline used an ephemeral `/tmp/shared-style.md` and non-Pixsembly output paths. With the skill, the response used the canonical `generate-set` command, explicitly serialized dashboard before settings, carried dashboard forward as the visual reference, and named both metadata files plus `.pixsembly/design/manifest.json` as the durable handoff.

## Self-review

- Confirmed the canonical provider module does not import any sibling skill.
- Confirmed exceptions redact configured API key and base URL values before crossing the CLI boundary.
- Confirmed metadata retains provider, display/provider model, call style, base URL, prompt checksum, references, size, and output path.
- Confirmed existing provider aliases and adapters were retained during migration.

## Concerns

None.

## Findings remediation

Follow-up TDD added five regression boundaries:

- A real subprocess provider failure verifies stderr contains neither traceback, chained cause, API key, nor configured base URL; the CLI emits only a redacted error.
- A conflict on any planned image or adjacent metadata file aborts the complete set before the first provider call, leaving prior artifacts and the manifest untouched.
- A path already recorded in the design manifest is also an immutable conflict, even if its artifact is missing.
- Unsafe and duplicate screen IDs are rejected before prompt/output path resolution.
- `generate-set` loads `.env` and `.env.local` from `--project-root` before deriving model/provider defaults, allowing project-local `OPENAI_SUB_*` values to select Right Code without printing them.

Fresh verification after remediation:

```text
rtk python3 -m unittest tests.test_image_providers tests.test_mockup_generation tests.test_skill_layout -v
Ran 24 tests ... OK

rtk python3 -m unittest discover -s tests
Ran 126 tests ... OK
```
