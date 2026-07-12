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
