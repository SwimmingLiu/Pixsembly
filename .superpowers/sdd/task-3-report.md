# Task 3 Report: Boundary-Connected Transparency Preparation

## Result

Implemented local perceptual key-color removal seeded only from qualifying pixels on all four canvas edges. The preparation consumer now requires an immutable revisioned background-contract manifest record and a passed raw-background validation bound to the current raw and contract checksums before publishing.

## RED evidence

Code RED command:

```text
rtk python3 -m unittest tests.test_asset_pipeline -v
```

Observed before production implementation:

```text
Ran 111 tests in 1.722s
FAILED (errors=3)
AttributeError: module 'preparing_transparent_assets' has no attribute 'connected_key_color_to_alpha'
```

After the pixel API became green, the validation-gate test was added and the same command produced four expected failures: failed status, stale raw checksum, stale contract checksum, and stale revision each incorrectly returned success.

Skill-document RED command:

```text
rtk python3 -m unittest tests.test_asset_pipeline -v
```

Observed:

```text
Ran 113 tests in 2.126s
FAILED (failures=1)
AssertionError: 'background contract' not found
```

## GREEN evidence

Required command:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_end_to_end tests.test_skill_layout -v
```

Result:

```text
Ran 134 tests in 5.416s
OK
```

Additional checks:

```text
rtk git diff --check
rtk python3 -m py_compile skills/preparing-transparent-assets/scripts/prepare_image_asset.py
rtk file tests/fixtures/assets/key-color-internal-subject.png tests/fixtures/assets/key-color-hole.png
```

All exited zero. Both fixtures are valid 9x9 8-bit RGB PNGs.

## Changed files

- `skills/preparing-transparent-assets/scripts/prepare_image_asset.py`: local Lab/Delta-E boundary flood fill, reached-band feathering, descriptor-anchored no-follow contract/metadata reads, validation/checksum/revision gates, contract-bound prepared metadata.
- `skills/preparing-transparent-assets/SKILL.md`: revision-bound validation and boundary-connected removal workflow.
- `tests/test_asset_pipeline.py`: RED/GREEN pixel, validation, binding, and documentation coverage; workspace fixtures now represent Task 1/2 artifacts.
- `tests/fixtures/assets/key-color-internal-subject.png`: isolated key-color subject pixel and protected white detail.
- `tests/fixtures/assets/key-color-hole.png`: key-color hole connected to the canvas boundary.

## Self-review

- Flood traversal is four-neighbor and begins only at four-edge pixels inside threshold plus feather band.
- Only reached pixels receive alpha changes; isolated identical-color pixels remain opaque.
- Exact key pixels become transparent, reached feather-band pixels become semi-transparent, and an isolated feather-colored pixel stays opaque.
- `contract_and_pad` still performs alpha contraction before despilling semi-transparent pixels.
- Contract and raw metadata are opened through descriptor-relative directories with `O_NOFOLLOW`; checksums use the exact bytes read.
- Contract path, checksum, positive integer revision, screen, asset, mode, raw checksum, validation status, and validation contract checksum must agree before destination preflight or transaction creation.
- Existing hard-link no-clobber publication, rollback, immutable destinations, descriptor cleanup, and sibling-skill isolation remain covered by the regression suite.

## Risks / boundaries

- Delta E 1976 is intentionally duplicated locally to preserve skill isolation and match the upstream validator; future color-space changes must update both implementations together.
- The implementation validates all preparation-consumed contract fields and checksum/identity bindings rather than duplicating the full Task 1 candidate-evidence validator. The immutable contract is already producer-validated; malformed consumed fields still fail closed.
- Distance calculation stores one float per image pixel before flooding. This is deterministic and simple, but very large source images have proportional memory cost.

## Commit

Requested message: `fix: preserve subject colors during transparency preparation`.

## Review-fix cycle

### RED evidence

The covering module reproduced all three review findings before fixes:

```text
test_feather_chain_does_not_connect_an_isolated_exact_key_pixel ... FAIL
AssertionError: 39 != 255
test_preparation_rejects_image_over_pixel_budget_before_decode ... ERROR
AttributeError: ... has no attribute 'MAX_IMAGE_PIXELS'
test_preparer_contract_validator_rejects_nonfinite_invalid_and_extra_values ... ERROR
AttributeError: ... has no attribute 'validate_background_contract'
Ran 116 tests in 1.885s
FAILED (failures=1, errors=8)
```

The skill-document RED subsequently failed because it did not yet state the pixel budget or non-propagating feather rule.

### GREEN evidence

Final covering command:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_contracts tests.test_end_to_end tests.test_skill_layout -v
```

Result:

```text
Ran 148 tests in 5.405s
OK
```

`rtk git diff --check` and `rtk python3 -m py_compile` for the three changed Python consumers/producers also exited zero immediately before the final suite.

### Review findings resolved

- Flood traversal now admits only pixels at or below `threshold_delta_e`. Core membership uses a compact `bytearray`, is marked on enqueue, and a separate compact mask feathers only immediate four-neighbor pixels adjacent to reached core. A feather chain no longer exposes an isolated exact key-color subject pixel.
- Preparation now has a full local closed-contract validator matching producer/generator semantics: exact fields, exact six-color palette and candidate evidence, one matching selection, finite bounded metrics, positive revision, exact paths/checksums, identity, and processing bounds.
- `edge_contract` is consistently bounded to the approved safe maximum of 8 in the public schema, producer, generator consumer, and preparer. A shared parity corpus proves 8 is accepted and 9 is rejected by all three Python validators; it also covers revision zero, NaN, infinity, and arbitrary candidate colors.
- Preparation enforces a 16,777,216 decoded-pixel ceiling before `load()` or conversion, promotes Pillow decompression-bomb warnings to failures, and catches decompression-bomb errors. Tests cover a no-decode oversized image object and a real oversized PNG IHDR.
- Flood memory no longer contains per-pixel Python float matrices or tuple sets. It uses two one-byte-per-pixel masks and integer queue indices; Delta E is computed only during core discovery and local feather evaluation.

### Remaining risks

- Pillow still parses enough container metadata to expose decoded dimensions before the explicit project ceiling is checked; decompression-bomb warnings/errors are converted into `PreparationError` and no pixel decode occurs.
- The local producer/generator/preparer validators intentionally duplicate a public contract for skill isolation. The parity corpus must be extended whenever that public contract evolves.

## Test-harness review fix

The isolated class command exposed a remaining order dependency:

```text
rtk python3 -m unittest tests.test_asset_pipeline.TransparentPreparationTests -v
setUpClass ... ERROR
ModuleNotFoundError: No module named 'background_contract'
Ran 0 tests in 0.005s
FAILED (errors=1)
```

`TransparentPreparationTests.setUpClass` now loads and registers the exact local `background_contract.py` dependency before loading `asset_prompts.py`, rather than relying on an earlier test class to populate `sys.modules`. No production file changed.

Focused GREEN:

```text
rtk python3 -m unittest tests.test_asset_pipeline.TransparentPreparationTests -v
Ran 29 tests in 0.141s
OK
```

Full affected GREEN:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_contracts tests.test_end_to_end tests.test_skill_layout -v
Ran 148 tests in 5.149s
OK
```
