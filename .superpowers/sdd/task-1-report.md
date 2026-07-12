# Task 1 Report: Background Contract Schema and Candidate Analysis

## Result

Implemented the immutable background-contract producer and evidence-based fixed-palette key-color selection for `writing-asset-prompts`, scoped to Task 1.

## RED evidence

Command:

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetPromptTests -v
```

Observed before production implementation:

```text
setUpClass (tests.test_asset_pipeline.AssetPromptTests) ... ERROR
FileNotFoundError: .../skills/writing-asset-prompts/scripts/background_contract.py
Ran 0 tests in 0.001s
FAILED (errors=1)
```

The failure was expected: the newly specified selector module and contract implementation did not exist. The focused class load was used to establish RED immediately after adding the Task 1 tests; no production code existed at that point.

## GREEN evidence

Focused command:

```text
rtk python3 -m unittest tests.test_asset_pipeline.AssetPromptTests -v
```

Result:

```text
Ran 10 tests in 0.056s
OK
```

Required regression command:

```text
rtk python3 -m unittest tests.test_asset_pipeline tests.test_contracts tests.test_skill_layout -v
```

Result:

```text
Ran 83 tests in 0.612s
OK
```

Additional verification:

```text
rtk python3 -m py_compile skills/writing-asset-prompts/scripts/asset_prompts.py skills/writing-asset-prompts/scripts/background_contract.py
```

Result: exit status 0, no output.

## Changed files

- `schemas/background-contract.schema.json`: strict Draft 2020-12 public contract schema with closed top-level and candidate objects.
- `skills/writing-asset-prompts/scripts/background_contract.py`: dependency-free sRGB-to-Lab/Delta E 1976 analysis, fixed palette, deterministic scoring, hard eligibility gates, structured `no_safe_key_color`.
- `skills/writing-asset-prompts/scripts/asset_prompts.py`: crop analysis, exact selected-color rendering, reference/prompt checksum binding, immutable prompt/contract preflight, combined transactional publication and rollback.
- `skills/writing-asset-prompts/templates/transparent.md`: perceptual-color exclusion and silhouette-separation requirements.
- `skills/writing-asset-prompts/SKILL.md`: background-contract ownership, failure, immutability, and transactional workflow.
- `tests/test_asset_pipeline.py`: contract closure, determinism, white exclusion, crop conflict, hard failure, checksum, immutability, and rollback coverage; reference fixtures now use valid PNGs.
- `tests/fixtures/assets/key-color-selection.png`: pixel fixture containing a green subject region used to prove evidence-based avoidance.

## Self-review

- The candidate palette is exactly green, magenta, cyan, blue, red, and yellow; white and neutral colors are absent.
- Candidate order is deterministic by descending score with fixed-palette position as a stable tie-breaker.
- Unsafe candidates cannot win by score: selection is restricted to candidates passing minimum distance, edge distance, and conflict-ratio hard thresholds.
- Every persisted candidate includes minimum Delta E, edge minimum Delta E, conflict ratio, score, decision, and reason.
- Prompt and contract are staged together and all newly promoted artifacts plus the manifest are rolled back on publication failure.
- Existing differing prompt or contract content aborts before publication; identical reruns remain allowed.
- Opaque assets retain their separate prompt behavior and do not receive key-color contracts.
- The implementation remains local to the owning skill and imports no sibling skill.

## Risks / follow-up boundaries

- Threshold constants and the initial material-risk penalties are deterministic conservative defaults from the approved design; later validator/preparation tasks must consume the immutable values rather than recompute or change selection.
- Background contracts are published but intentionally are not yet consumed by generation/preparation; those are later tasks in the approved plan.
- The exact RED command in the brief names the whole module; the captured RED was the narrower new-test class so that unrelated existing tests did not obscure the missing-module failure. The exact required multi-module GREEN command passed.

## Commit

Created with the requested message: `feat: add evidence-based background contracts`. The final hash is reported to the parent agent alongside this report (embedding a commit's own final hash in its contents is not possible).
