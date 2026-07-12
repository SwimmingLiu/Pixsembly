# Task 2 Report: Raw Background Validation and Single-Call Generation

## Status

DONE

## RED evidence

Command:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers -v
```

Observed before production implementation:

```text
Ran 90 tests in 1.250s
FAILED (failures=2, errors=2)
```

Expected gaps were observed: `background_validation.py` did not exist, generated metadata had no `background_validation`, a changed contract checksum did not stop provider calls, and a contract-validation failure returned success after provider generation. The documentation RED test separately failed because the Skill did not state single-call or retry-approval authority.

## GREEN evidence

Command:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers tests.test_end_to_end -v
```

Observed after implementation:

```text
Ran 101 tests in 5.010s
OK
```

Additional check:

```text
rtk git diff --check
```

Completed with no errors.

## Changed files

- `skills/generating-image-assets/scripts/background_validation.py` (new)
- `skills/generating-image-assets/scripts/generate_assets.py`
- `skills/generating-image-assets/scripts/plan_contract.py`
- `skills/generating-image-assets/SKILL.md`
- `tests/test_asset_pipeline.py`
- `tests/test_image_providers.py`
- `tests/test_end_to_end.py` (updates the existing generation fixture to satisfy the new consumed contract)
- `tests/fixtures/assets/nonuniform-key-background.png` (new)
- `tests/fixtures/assets/key-color-subject-conflict.png` (new)

## Self-review

- The validator converts a copy to RGB and never mutates provider pixels.
- Background analysis uses Lab Delta E, all borders/corners, and a four-neighbor boundary flood.
- Prompt, reference, contract, and raw checksums are verified/bound before completed publication.
- Contract validation is duplicated locally through the generator's public contract module; no sibling Skill import or runtime path was added.
- The successful path defaults to one provider call. Validation failure cannot spend a retry and publishes no completed raw artifact. `--max-attempts` is limited and documented as explicit provider-transport retry authority.
- Existing descriptor-relative, no-follow destination publication and rollback remain in place; failures persist redacted messages only.

## Risks / follow-up boundary

- Disconnected key-color islands are deliberately classified as `subject_color_conflict`. Explicit safe-hole handling belongs to Task 3 and must not weaken this raw-validation gate implicitly.
- The local consumer validates the fields used by generation and the exact top-level Task 1 shape. Task 4 may centralize additional orchestration-level schema parity without introducing sibling imports.
