# Safe Key-Color and Full Workflow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement an evidence-based, single-generation transparency pipeline, prove all eleven Pixsembly Skills in one deterministic product case, fix integration defects, and publish the verified branch.

**Architecture:** `writing-asset-prompts` produces an immutable background contract from an approved reference crop; `generating-image-assets` consumes it, calls the provider once, and records raw-background validation; `preparing-transparent-assets` consumes the validated raw image and removes only boundary-connected key color locally. A deterministic “Aurora Weather” case exercises the public orchestrator and every specialist artifact from requirement through visual verification without external paid calls.

**Tech Stack:** Python 3 standard library, Pillow, JSON Schema-compatible closed contracts, `unittest`, shell public CLIs, Git/GitHub.

## Global Constraints

- The normal successful transparent-asset path performs exactly one image-provider call.
- Local background analysis, raw validation, and alpha preparation perform no provider calls.
- Every new public object uses an exact versioned schema and rejects additional fields.
- Contract, prompt, reference crop, raw image, validation record, and prepared image are checksum-linked.
- Key-color removal is boundary-connected; isolated matching subject pixels remain opaque.
- Interactive retries require user approval; automatic retries require an explicit bounded budget.
- Preserve skill isolation: no imports or runtime paths into sibling skill script directories.
- Preserve all unrelated changes in the original main checkout.
- Every implementation task follows RED → GREEN → review → commit.

---

### Task 1: Background Contract Schema and Candidate Analysis

**Files:**
- Create: `schemas/background-contract.schema.json`
- Create: `skills/writing-asset-prompts/scripts/background_contract.py`
- Modify: `skills/writing-asset-prompts/scripts/asset_prompts.py`
- Modify: `skills/writing-asset-prompts/templates/transparent.md`
- Modify: `skills/writing-asset-prompts/SKILL.md`
- Modify: `tests/test_asset_pipeline.py`
- Create: `tests/fixtures/assets/key-color-selection.png`

**Interfaces:**
- Consumes: approved plan asset, reference crop path/checksum, prompt path/checksum, material-risk list.
- Produces: `select_key_color(image: Image.Image, risks: list[str]) -> dict` and `.pixsembly/assets/background-contracts/<screen-id>/<asset-id>.json`.
- Contract fields: `schema_version`, `screen_id`, `asset_id`, `mode`, `selected_color`, `threshold_delta_e`, `feather_delta_e`, `edge_contract`, `padding`, `despill`, `material_risks`, `candidates`, `reference_crop`, `reference_checksum`, `prompt_path`, `prompt_checksum`.

- [ ] **Step 1: Add RED contract and selection tests**

  Add tests proving exact-schema rejection, deterministic candidate ordering, white exclusion, avoidance of colors present in the crop, checksum binding, immutable publication, and `no_safe_key_color` when every candidate violates hard thresholds.

- [ ] **Step 2: Verify RED**

  Run: `rtk python3 -m unittest tests.test_asset_pipeline -v`

  Expected: FAIL because the schema, selector, and contract artifact do not exist.

- [ ] **Step 3: Implement local candidate analysis**

  Implement sRGB-to-Lab conversion and Delta E 1976 without adding a new dependency. Score the fixed palette `#00ff00`, `#ff00ff`, `#00ffff`, `#0000ff`, `#ff0000`, `#ffff00`; store minimum distance, edge minimum distance, conflict ratio, score, decision, and reason. Hard-reject unsafe candidates rather than selecting the highest unsafe score.

- [ ] **Step 4: Bind the prompt and contract transactionally**

  Render the exact selected color into `transparent.md`, calculate prompt/reference checksums, stage prompt and contract together, and roll back both on any publication failure. Never rewrite an existing immutable contract.

- [ ] **Step 5: Verify GREEN and commit**

  Run: `rtk python3 -m unittest tests.test_asset_pipeline tests.test_contracts tests.test_skill_layout -v`

  Expected: PASS.

  Commit: `feat: add evidence-based background contracts`

### Task 2: Raw Background Validation and Single-Call Generation

**Files:**
- Create: `skills/generating-image-assets/scripts/background_validation.py`
- Modify: `skills/generating-image-assets/scripts/generate_assets.py`
- Modify: `skills/generating-image-assets/scripts/plan_contract.py`
- Modify: `skills/generating-image-assets/SKILL.md`
- Modify: `tests/test_asset_pipeline.py`
- Modify: `tests/test_image_providers.py`
- Create: `tests/fixtures/assets/nonuniform-key-background.png`
- Create: `tests/fixtures/assets/key-color-subject-conflict.png`

**Interfaces:**
- Consumes: immutable background contract, prompt, reference crop, provider result.
- Produces: `validate_raw_background(image: Image.Image, contract: dict) -> dict` and checksum-bound `.png.json` metadata with `background_validation`.
- Failure codes: `background_not_uniform`, `key_color_absent`, `subject_color_conflict`, `ambiguous_boundary`.

- [ ] **Step 1: Add RED validation and provider-count tests**

  Test uniform success, missing color, gradient/shadow, conflicting internal islands, contract checksum mismatch, and exactly one fake-provider call for the successful batch. Test that failed validation publishes no generatable raw record and performs no implicit retry.

- [ ] **Step 2: Verify RED**

  Run: `rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers -v`

  Expected: FAIL because raw validation and background-contract consumption are absent.

- [ ] **Step 3: Implement non-mutating raw validation**

  Measure border/corner uniformity and a boundary-connected provisional background mask in Lab space. Bind the result to raw, prompt, and contract checksums. Keep provider error messages redacted and artifact publishing transactional.

- [ ] **Step 4: Enforce retry authority**

  Default to one attempt for a background-contract validation failure. Permit retry only through an explicit manifest/configured budget and record the next approved candidate; interactive mode requires a recorded user approval.

- [ ] **Step 5: Verify GREEN and commit**

  Run: `rtk python3 -m unittest tests.test_asset_pipeline tests.test_image_providers tests.test_end_to_end -v`

  Expected: PASS.

  Commit: `feat: validate generated key-color backgrounds`

### Task 3: Boundary-Connected Transparency Preparation

**Files:**
- Modify: `skills/preparing-transparent-assets/scripts/prepare_image_asset.py`
- Modify: `skills/preparing-transparent-assets/SKILL.md`
- Modify: `tests/test_asset_pipeline.py`
- Create: `tests/fixtures/assets/key-color-internal-subject.png`
- Create: `tests/fixtures/assets/key-color-hole.png`

**Interfaces:**
- Consumes: approved background contract plus passed raw-background validation bound to the current raw checksum.
- Produces: prepared PNG and metadata bound to the same contract/revision.
- Produces: `connected_key_color_to_alpha(image: Image.Image, strategy: dict) -> Image.Image`.

- [ ] **Step 1: Add RED pixel tests**

  Prove boundary background becomes transparent, isolated identical-color subject pixels remain opaque, connected holes are removed, protected white details survive, feathering affects only the reached boundary band, contraction precedes despill, and invalid/stale validation publishes nothing.

- [ ] **Step 2: Verify RED**

  Run: `rtk python3 -m unittest tests.test_asset_pipeline -v`

  Expected: FAIL because current key-color removal is global.

- [ ] **Step 3: Implement boundary-connected removal**

  Flood from qualifying four-edge pixels, preserve isolated matching islands, feather from the reached region, then contract and despill. Retain existing no-follow reads, inode-stable transactional publication, cleanup, and immutable destinations.

- [ ] **Step 4: Verify GREEN and commit**

  Run: `rtk python3 -m unittest tests.test_asset_pipeline tests.test_end_to_end tests.test_skill_layout -v`

  Expected: PASS.

  Commit: `fix: preserve subject colors during transparency preparation`

### Task 4: Orchestration, Contracts, and Documentation Integration

**Files:**
- Modify: `skills/using-pixsembly/scripts/pixsembly_state.py`
- Modify: `skills/using-pixsembly/SKILL.md`
- Modify: `docs/artifact-contracts.md`
- Modify: `README.md`
- Modify: `scripts/verify_plugin.py`
- Modify: `tests/test_orchestrator.py`
- Modify: `tests/test_contracts.py`
- Modify: `tests/test_skill_layout.py`

**Interfaces:**
- Consumes: background-contract and raw-validation state.
- Produces: stale propagation, resume routing, and approval handling for `background_contract` and `raw_background_validation` artifacts.

- [ ] **Step 1: Add RED orchestration tests**

  Cover missing/stale contract routing to prompt writing, invalid raw background blocking preparation, interactive retry approval, automatic explicit-budget retry, checksum drift invalidating raw/prepared/frontend/verification, and arbitrary entry rejecting unbound artifacts.

- [ ] **Step 2: Verify RED**

  Run: `rtk python3 -m unittest tests.test_orchestrator tests.test_contracts -v`

  Expected: FAIL on new artifact/state expectations.

- [ ] **Step 3: Implement routing and public documentation**

  Extend only artifact contracts and routing; do not add or merge public Skills. Document the successful one-call path and distinguish local image processing from provider generation.

- [ ] **Step 4: Verify GREEN and commit**

  Run: `rtk python3 scripts/verify_plugin.py`

  Expected: `Pixsembly plugin verified: 11 skills`.

  Run: `rtk python3 -m unittest tests.test_orchestrator tests.test_contracts tests.test_skill_layout -v`

  Expected: PASS.

  Commit: `feat: integrate background contracts into Pixsembly workflow`

### Task 5: Full Eleven-Skill “Aurora Weather” Case

**Files:**
- Create: `examples/aurora-weather/README.md`
- Create: `examples/aurora-weather/requirement.json`
- Create: `examples/aurora-weather/mockup.png`
- Create: `examples/aurora-weather/candidates.json`
- Create: `examples/aurora-weather/fake-provider-output.png`
- Create: `examples/aurora-weather/expected/` artifact snapshots required by the runner
- Create: `scripts/run_full_skill_case.py`
- Create: `tests/test_full_skill_case.py`

**Interfaces:**
- Consumes: public CLIs and schemas of all eleven Skills.
- Produces: an isolated temporary workspace, an execution ledger naming all eleven Skills, canonical `.pixsembly` artifacts, generated static HTML frontend, reference/candidate screenshots, visual report, and final machine-readable case report.

- [ ] **Step 1: Define the deterministic case and RED audit**

  Use a weather-dashboard requirement with an aurora hero illustration that needs a transparent standalone asset and contains internal green pixels. The fake provider returns a magenta-background image so candidate selection and internal-color preservation are observable. Test that all eleven public Skill names appear exactly once or more in the execution ledger and that each claimed stage has a real checksum-valid artifact.

- [ ] **Step 2: Run RED**

  Run: `rtk python3 -m unittest tests.test_full_skill_case -v`

  Expected: FAIL because the case runner and snapshots do not exist.

- [ ] **Step 3: Implement the public-interface runner**

  Invoke public subprocess CLIs where available. For AI-only reasoning stages, feed deterministic checked-in inputs and validate the exact artifacts those Skills own; never fabricate completed manifests without files. Use a local fake provider and no network or paid API.

- [ ] **Step 4: Assert end-to-end outcomes**

  Require: two approval modes covered across case/tests; selected magenta contract; one provider call; internal green subject retained; prepared alpha valid; UI IR validates; HTML adapter output exists; visual exact-match passes; shifted candidate emits corrections and bounded stop; no secret-like output; resume rerun makes zero new provider calls.

- [ ] **Step 5: Verify GREEN and commit**

  Run: `rtk python3 scripts/run_full_skill_case.py --output /tmp/pixsembly-aurora-case`

  Expected: final report has `status: passed`, `skills_verified: 11`, and explicit provider accounting of `provider_calls_total: 2`, `asset_provider_calls: 1`, `mockup_provider_calls: 1`, and `resume_provider_calls: 0`. The exactly-one constraint applies to the successful asset-generation path; the separately user-approved mockup-generation stage accounts for the other provider call in the complete workflow.

  Run: `rtk python3 -m unittest tests.test_full_skill_case tests.test_end_to_end -v`

  Expected: PASS.

  Commit: `test: exercise all Pixsembly skills in one workflow`

### Task 6: Completion Audit, Release Verification, and Remote Publication

**Files:**
- Modify only files proven defective by the Task 5 case or final audit.
- Create: `docs/superpowers/reports/2026-07-12-pixsembly-full-workflow-audit.md`

**Interfaces:**
- Consumes: design completion criteria, implementation plan, full case report, Git state, remote configuration.
- Produces: requirement-by-requirement evidence report and a pushed `codex/pixsembly-skill-suite` branch.

- [ ] **Step 1: Audit every requirement with authoritative evidence**

  Map each safe-key-color design criterion, all eleven Skills, interactive/automatic modes, arbitrary entry, resume, stale propagation, React/Vue/HTML adapters, four visual stop conditions, security invariants, and the Aurora case to exact files and fresh command output.

- [ ] **Step 2: Fix only proven gaps and independently review**

  Add a failing regression test for every discovered defect, implement the minimal aligned fix, rerun the affected suite, and obtain fresh spec and quality review.

- [ ] **Step 3: Run fresh release verification**

  Run: `rtk python3 scripts/verify_plugin.py`

  Run: `rtk python3 scripts/run_full_skill_case.py --output /tmp/pixsembly-aurora-release`

  Run: `rtk python3 -m unittest discover -s tests -v`

  Run: `rtk git diff --check`

  Run: `rtk git status --short`

  Expected: verifier reports 11 Skills, case passes with one provider call, all tests pass, diff check is empty, and worktree is clean.

- [ ] **Step 4: Confirm original checkout preservation**

  Compare the original checkout's pre-existing dirty paths with the recorded list and verify they remain untouched.

- [ ] **Step 5: Commit audit and push**

  Commit: `docs: audit complete Pixsembly workflow`

  Run: `rtk git push -u origin codex/pixsembly-skill-suite`

  Expected: remote branch is created or updated successfully and local HEAD equals `origin/codex/pixsembly-skill-suite`.
