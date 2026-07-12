# Pixsembly full-workflow completion audit

Date: 2026-07-13  
Branch: `codex/pixsembly-skill-suite`  
Authority: approved `2026-07-12-pixsembly-skill-suite-design.md`, `2026-07-12-safe-key-color-transparency-design.md`, and their corresponding implementation plans.

## Conclusion

The current branch satisfies the implementation, contract, integration, installation, security, and authentic-workflow requirements audited below. No product defect was reproduced, so this audit changes documentation only. One formal evidence gap remains: the approved design says every skill must pass its documented behavior tests, but only the five control plus five skill-enabled `verifying-visual-fidelity` fresh-context probes are programmatically checked. Other `tests/skill_behavior/` Markdown files are durable baseline/with-skill records, not tests executed by `unittest` discovery. Functional and public-CLI coverage exists for all eleven skills, but this audit cannot claim fresh execution of eleven behavior-probe sets.

The release case is an authentic owner-command workflow: it reported `status: passed`, `skills_verified: 11`, one mockup provider call, one asset provider call, zero resume calls, and zero successful external connections. The successful transparent-asset path therefore uses exactly one asset-provider call; the full UI workflow uses two calls because mockup generation is a separate approved stage.

## Fresh release evidence

| Command | Result |
| --- | --- |
| `rtk python3 scripts/verify_plugin.py` | Exit 0; `Pixsembly plugin verified: 11 skills`. |
| `rtk python3 scripts/run_full_skill_case.py --output /tmp/pixsembly-aurora-release` | Exit 0; `status: passed`, `skills_verified: 11`, provider accounting `total=2`, `asset=1`, `mockup=1`, `resume=0`; visual scores `1.0`, `0.994747`, `0.995752`; persisted stop reason `max_iterations`; sandbox enforced; successful external connections `0`. |
| `rtk python3 -m unittest discover -s tests -v` | Exit 0; all discovered tests passed. A fresh `-q` rerun also exited 0. Expected redacted error messages are assertions from negative-path security and transaction tests, not failures. |
| `rtk git diff --check` | Exit 0, no findings (run after creating this audit and report). |
| `rtk git status --short` | Before this audit the feature worktree was clean; after creation it contained only this audit and `task-6-report.md`; final post-commit status is recorded in the handoff report. |

## Eleven-skill and installation inventory

`scripts/verify_plugin.py:15-27` defines the exact canonical set and verifies both plugin manifests, frontmatter, executable scripts, schemas, and sibling-skill isolation. The fresh verifier found exactly these eleven installed skills:

1. `using-pixsembly`
2. `writing-design-prompts`
3. `generating-ui-mockups`
4. `planning-image-assets`
5. `writing-asset-prompts`
6. `generating-image-assets`
7. `preparing-transparent-assets`
8. `extracting-ui-ir`
9. `validating-ui-ir`
10. `generating-frontend`
11. `verifying-visual-fidelity`

The fresh Aurora execution ledger in `/tmp/pixsembly-aurora-release/case-report.json` contains every name, public owner commands, checksum-attributed outputs, and immutable audit snapshots. `tests/test_full_skill_case.py:125-222` independently derives the set and validates provenance instead of trusting runner claims.

## Skill-suite completion criteria

| Explicit requirement | Authoritative current evidence |
| --- | --- |
| Eleven discoverable skills with valid metadata | Fresh verifier output; `scripts/verify_plugin.py:15-27`; `tests/test_skill_layout.py`. |
| Codex and Claude install canonical `skills/` | `.codex-plugin/plugin.json`, `.claude-plugin/plugin.json`; verifier and layout tests. |
| Skill behavior and deterministic tool tests | Deterministic functional/tool and public-CLI tests for all skills passed in full discovery. `tests/test_visual_fidelity.py` programmatically checks the five control plus five skill-enabled fresh-context behavior probes. Other `tests/skill_behavior/` Markdown files are documentation/baseline fixtures and are not executed by discovery. Therefore fresh all-eleven behavior-probe execution remains an evidence gap against the literal completion criterion. |
| Producer-consumer contracts | `tests/test_contracts.py`, `tests/test_design_pipeline.py`, `tests/test_asset_pipeline.py`, `tests/test_ui_ir.py`, `tests/test_orchestrator.py`; all passed in full discovery. |
| Interactive and automatic end to end | `tests/test_end_to_end.py:107-144` proves both approval gates, `approved_by: user`, and `approved_by: automation`; Aurora itself exercises user design approval and automation asset approval. |
| Arbitrary-stage entry | `tests/test_end_to_end.py:167-181` proves confirmed-mockup entry and prepared-asset plus CLI-validated UI IR entry, including rejection of missing claims. |
| Resume interrupted work | `tests/test_end_to_end.py:146-156` proves only missing raw output is generated and valid output is preserved; Aurora rerun records `resume_provider_calls: 0`. |
| Checksum drift and downstream stale propagation | `tests/test_end_to_end.py:158-165`, `tests/test_contracts.py`, and `tests/test_orchestrator.py` prove changed mockup/contract inputs stale assets, UI IR, frontend, and verification. |
| React, Vue, and static HTML are internal adapters | `tests/test_frontend_generation.py:121-157` generates all three with assets and responsive CSS; the exact eleven-skill verifier proves adapters are not public skills. Explicit selection and existing-project detection are covered by the same module. |
| Visual reports and correction loop | `skills/verifying-visual-fidelity/scripts/compare_mockup.py`, `verification_loop.py`, and `tests/test_visual_fidelity.py`; Aurora captures real Chrome screenshots, emits corrections, regenerates frontend, and bases its stop on persisted reports. |
| Four required visual terminal conditions | `tests/test_visual_fidelity.py:191-224` covers quality threshold, maximum iterations, no material improvement, and user decision. The implementation also supports non-recoverable failure as the design's separate error terminal. |
| Preserve unrelated working-tree changes | See preservation section below. |

## Safe key-color completion criteria

| Criterion | Authoritative current evidence |
| --- | --- |
| Strict immutable public background contract | `schemas/background-contract.schema.json`; producer/consumer parity tests in `tests/test_asset_pipeline.py`; real Draft 2020-12 validation test; immutable revisioned publication. |
| Evidence-based selection, not green/magenta prose | `background_contract.py` uses fixed-palette sRGB-to-Lab/CIE76 scoring, crop/edge distances, conflict ratios, material risks, deterministic order, and hard rejection; `test_key_color_selection_is_deterministic_excludes_white_and_avoids_crop_colors` and terminal no-safe-color test pass. |
| Exact selected color in prompt | Prompt/contract checksum publication tests pass; Aurora selected measured-safe `#ff00ff` and the runner verifies that exact value in the provider prompt. |
| One provider call on successful asset path | Aurora `asset_provider_calls: 1`; `resume_provider_calls: 0`; generation unit tests enforce a single default attempt and explicit retry authority. |
| Validate raw output before processing | `background_validation.py` checks all borders/corners, connected coverage, uniformity, gradients/shadows, conflicts, and checksum bindings. Preparation rejects invalid or stale validation before writes. |
| Boundary-connected removal | `connected_key_color_to_alpha` floods from four canvas boundaries; tests at `tests/test_asset_pipeline.py:1595-1628` prove connected removal, connected holes, bounded feathering, and preservation of isolated matching pixels. |
| Internal matching colors and protected details survive | Pixel fixtures prove internal key-colored subject islands, internal green Aurora pixels, whites, brand colors, glass, antialiasing, holes, contraction, feathering, and despill behavior. |
| Retry is explicit, bounded, mode-aware, auditable | Generation tests cover fresh mode-matching authorization, cumulative automatic budgets, user authority, candidate revisions, attempt persistence, and resume; silent retries are rejected. |
| Checksum linkage and immutability | Contract, prompt, crop, raw image, validation metadata, and prepared image checksums are validated across the asset suites; changed or stale evidence publishes no downstream artifact. |

## Security and failure invariants

The full suite freshly passed adversarial coverage for path confinement, `O_NOFOLLOW` traversal, ancestor and leaf substitution, descriptor-relative same-filesystem publication, no-clobber promotion, atomic replacement, rollback, immutable outputs, file-descriptor cleanup, concurrent workspace isolation, strict closed objects, redacted failures, and secret-free reports. `scripts/verify_plugin.py` additionally rejects direct, constructed, and dynamic runtime paths into sibling skill scripts.

The Aurora runner adds end-to-end defenses: it rejects symlink ancestors and nonempty output directories, never recursively deletes an output, denies non-loopback Python network calls, confines Chrome with the OS sandbox and loopback deny proxy, records blocked external attempts, redacts the fake API key as `******`, scans textual artifacts for secrets, and independently validates every claimed artifact/checksum.

## Authentic Aurora evidence

The fresh `/tmp/pixsembly-aurora-release/case-report.json` proves all specialist outputs were produced by their public owner commands. It includes design brief/prompt, generated and approved mockup, reviewed asset plan/crop, immutable magenta contract/prompt, unchanged raw provider PNG plus validation, prepared alpha asset retaining internal green, UI IR and validation, static HTML generation, real Chrome captures, baseline/shift/corrected visual reports, corrections consumed by frontend regeneration, and a persisted bounded stop. `tests/test_full_skill_case.py:125-222` recomputes checksums and validates approvals, pixels, provenance, network accounting, provider accounting, and stop provenance.

## Original checkout preservation

The implementation plan records `.codex/skills/pixsembly-cut/` as protected migration evidence with pre-existing user changes. Preservation evidence is structural rather than a byte-for-byte before/after proof: work occurred in the isolated linked worktree on `codex/pixsembly-skill-suite`, the branch diff never targeted the original checkout's protected dirty paths, and those paths remain present and dirty. Pre-change content hashes were not durably recorded, so this audit does not claim their bytes are unchanged.

Reproducible original-checkout handoff snapshot immediately before push review (`rtk git -C /Users/swimmingliu/data/github-proj/Pixsembly status --short --untracked-files=all`):

```text
 M .codex/skills/pixsembly-cut/SKILL.md
 M .codex/skills/pixsembly-cut/scripts/pixsembly_assets.py
 M scripts/pixsembly_assets.py
 M tests/test_pixsembly_assets.py
?? .superpowers/brainstorm/.last-port
?? .superpowers/brainstorm/.last-token
?? .superpowers/brainstorm/65790-1783837545/content/artifact-contract-v1.html
?? .superpowers/brainstorm/65790-1783837545/content/orchestrator-state-machine-v1.html
?? .superpowers/brainstorm/65790-1783837545/content/skill-architecture-options.html
?? .superpowers/brainstorm/65790-1783837545/content/skill-boundaries-v1.html
?? .superpowers/brainstorm/65790-1783837545/content/skill-boundaries-v2.html
?? .superpowers/brainstorm/65790-1783837545/content/testing-installation-v1.html
?? .superpowers/brainstorm/65790-1783837545/content/waiting-for-spec-review.html
?? .superpowers/brainstorm/65790-1783837545/state/server-instance-id
?? .superpowers/brainstorm/65790-1783837545/state/server-stopped
?? canvas/cowart-selection.json
?? canvas/cowart-view-state.json
?? canvas/pages/manifest.json
?? canvas/pages/page/assets/pixsembly-landing-page-20260623-102222.png
?? canvas/pages/page/cowart-canvas.json
?? output/imagegen/env-right-code-test.png
?? output/imagegen/env-right-code-test.png.json
```

Current SHA-256 snapshot for the four protected tracked files:

```text
1cb377c7ea1ab9b2185628e3ff7bfaaf9a1cda709a047edc4c93a11f5f46b8dd  .codex/skills/pixsembly-cut/SKILL.md
3db82a30ba4b31258de04dd5ad7e5ddbf73793607a2c450d1d3710b6d6794b53  .codex/skills/pixsembly-cut/scripts/pixsembly_assets.py
3db82a30ba4b31258de04dd5ad7e5ddbf73793607a2c450d1d3710b6d6794b53  scripts/pixsembly_assets.py
a6d9e4fe359797b85f9d5285598b37b5684dce66607a0a8f29ef3972550dea2f  tests/test_pixsembly_assets.py
```

## Audit disposition

No proven product defect was found. The all-eleven fresh behavior-probe requirement remains an evidence gap, not a demonstrated runtime defect. Under the Task 6 constraint to fix only demonstrated defects, no production or test change was made. Remote publication is intentionally deferred to the parent agent's final branch review.
