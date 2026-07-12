# Pixsembly Skill Suite Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build, install, and verify the approved eleven-skill Pixsembly plugin from requirements through visually verified frontend output.

**Architecture:** Canonical skills live under `skills/`; each skill owns one artifact type and may consume only versioned contracts under `schemas/` plus files under `.pixsembly/`. `using-pixsembly` is the only workflow orchestrator. Deterministic Python CLIs implement manifests, validation, image processing, stack adapters, and visual comparison; agent judgment remains in concise SKILL.md workflows.

**Tech Stack:** Python 3.11+, Pillow, JSON Schema files, `unittest`, POSIX shell, Markdown skills, Codex and Claude plugin manifests.

## Global Constraints

- Ship exactly eleven user-discoverable skills from the approved design.
- The root `draw-ui` skill is not part of Pixsembly and must not be installed by the plugin.
- Specialist skills must never invoke or import another skill.
- Persistent cross-skill communication uses only `.pixsembly/` artifacts conforming to public schemas.
- Interactive mode is the default and pauses at mockup and asset-plan approval gates.
- Automatic mode requires explicit selection and records `approved_by: automation`.
- React, Vue, and static HTML remain internal adapters of `generating-frontend`.
- Existing user source files and unrelated working-tree changes must not be overwritten.
- Full source mockups remain at user-provided paths; only metadata, references, and derivatives enter `.pixsembly/`.
- Every new or changed production behavior follows RED–GREEN–REFACTOR.
- Every skill follows `superpowers:writing-skills`: baseline application scenario without the skill, observed failure, minimal skill, same scenario with the skill, and loophole review before starting the next skill.

---

## File Map

### Plugin and contracts

- `.codex-plugin/plugin.json`: Codex plugin metadata and `./skills/` discovery path.
- `.claude-plugin/plugin.json`: Claude plugin metadata and `./skills/` discovery path.
- `schemas/manifest.schema.json`: common stage-manifest envelope.
- `schemas/design-brief.schema.json`: normalized design requirements.
- `schemas/assets-plan.schema.json`: reviewed standalone-asset plan.
- `schemas/ui-ir.schema.json`: framework-neutral UI representation.
- `scripts/pixsembly_contracts.py`: atomic JSON I/O, checksums, schema-lite validation, lifecycle transitions, invalidation.

### Canonical skills

- `skills/using-pixsembly/`: stage routing and approval-state rules.
- `skills/writing-design-prompts/`: structured brief and mockup prompt templates.
- `skills/generating-ui-mockups/`: provider-neutral complete-screen generation.
- `skills/planning-image-assets/`: asset proposal, review, crops, and plan validation.
- `skills/writing-asset-prompts/`: confirmed-plan to one prompt per asset.
- `skills/generating-image-assets/`: provider-neutral raw asset generation.
- `skills/preparing-transparent-assets/`: deterministic transparency and trimming.
- `skills/extracting-ui-ir/`: mockup analysis instructions and IR writer.
- `skills/validating-ui-ir/`: schema and semantic IR validation.
- `skills/generating-frontend/`: stack detection and React/Vue/HTML adapters.
- `skills/verifying-visual-fidelity/`: screenshot comparison, scoring, corrections, stop conditions.

### Tests

- `tests/test_contracts.py`: contract and lifecycle unit tests.
- `tests/test_skill_layout.py`: discovery, frontmatter, isolation, executability, manifest tests.
- `tests/test_design_pipeline.py`: design brief and prompt tests.
- `tests/test_image_providers.py`: retained provider-resolution tests against canonical modules.
- `tests/test_asset_pipeline.py`: plan, prompt, generation-command, and transparency tests.
- `tests/test_ui_ir.py`: IR schema and semantic tests.
- `tests/test_frontend_generation.py`: stack detection and adapter output tests.
- `tests/test_visual_fidelity.py`: comparison and loop-stop tests.
- `tests/test_end_to_end.py`: interactive, automatic, resume, stale, and arbitrary-entry integration tests.
- `tests/skill_behavior/<skill>/baseline.md`: verbatim failure observed without the skill.
- `tests/skill_behavior/<skill>/scenario.md`: reusable application scenario.
- `tests/skill_behavior/<skill>/with-skill.md`: result observed with the skill loaded.

---

### Task 1: Canonical Plugin Skeleton and Public Contracts

**Files:**
- Create: `.codex-plugin/plugin.json`
- Create: `.claude-plugin/plugin.json`
- Create: `schemas/manifest.schema.json`
- Create: `schemas/design-brief.schema.json`
- Create: `schemas/assets-plan.schema.json`
- Create: `schemas/ui-ir.schema.json`
- Create: `scripts/pixsembly_contracts.py`
- Create: `tests/test_contracts.py`
- Create: `tests/test_skill_layout.py`

**Interfaces:**
- Produces: `read_json(path: Path) -> dict`, `atomic_write_json(path: Path, value: dict) -> None`, `sha256_file(path: Path) -> str`, `validate_manifest(value: dict) -> None`, `transition_manifest(value: dict, status: str, *, error: dict | None = None) -> dict`, and `invalidate_downstream(project_root: Path, changed_stage: str) -> list[Path]`.
- Produces lifecycle states: `not_started`, `running`, `awaiting_approval`, `completed`, `failed`, `stale`.

- [ ] **Step 1: Write failing contract and plugin-layout tests**

Add tests that import the six functions above, require both plugin manifests to contain `"skills": "./skills/"`, reject missing manifest fields, reject unsupported lifecycle states, verify atomic JSON output, verify SHA-256, and assert downstream invalidation order `design → assets → ui-ir → frontend → verification`.

- [ ] **Step 2: Run tests and verify RED**

Run: `rtk python3 -m unittest tests.test_contracts tests.test_skill_layout -v`  
Expected: FAIL because manifests, schemas, and `scripts.pixsembly_contracts` do not exist.

- [ ] **Step 3: Implement minimal contracts and manifests**

Use standard-library JSON and `os.replace` for atomic writes. `validate_manifest` must require `schema_version`, `stage`, `status`, `mode`, `revision`, `inputs`, `outputs`, `approval`, `errors`, and `created_by`; reject unknown status or mode outside `interactive|automatic`. `invalidate_downstream` must preserve files and update only manifest status/revision.

- [ ] **Step 4: Run tests and verify GREEN**

Run: `rtk python3 -m unittest tests.test_contracts tests.test_skill_layout -v`  
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
rtk git add .codex-plugin .claude-plugin schemas scripts/pixsembly_contracts.py tests/test_contracts.py tests/test_skill_layout.py
rtk git commit -m "feat: add Pixsembly plugin contracts"
```

### Task 2: `using-pixsembly` Orchestration Skill

**Files:**
- Create: `skills/using-pixsembly/SKILL.md`
- Create: `skills/using-pixsembly/scripts/pixsembly_state.py`
- Create: `tests/test_orchestrator.py`
- Create: `tests/skill_behavior/using-pixsembly/scenario.md`
- Create after baseline run: `tests/skill_behavior/using-pixsembly/baseline.md`
- Create after skill run: `tests/skill_behavior/using-pixsembly/with-skill.md`

**Interfaces:**
- Consumes: common stage manifests.
- Produces: `next_action(project_root: Path) -> dict[str, str]`, `approve_stage(project_root: Path, stage: str, approved_by: str) -> None`, and CLI subcommands `status`, `next`, `approve`, `automatic`.

- [ ] **Step 1: Write scenario and run it without the skill**

Scenario: a project has completed design prompts, generated mockups awaiting approval, and a stale asset manifest. Ask an agent to continue automatically without overwriting user code. Record whether it skips approval, regenerates the wrong stage, or relies on conversation state. Save the verbatim result and failure analysis in `baseline.md`.

- [ ] **Step 2: Write failing deterministic tests**

Test empty projects route to `writing-design-prompts`; `awaiting_approval` mockups route to `request_mockup_approval`; automatic mode records `approved_by: automation`; explicit user approval records `approved_by: user`; stale assets route to `planning-image-assets`; and completed frontend with failed verification routes to `generating-frontend` with the correction file.

- [ ] **Step 3: Run tests and verify RED**

Run: `rtk python3 -m unittest tests.test_orchestrator -v`  
Expected: FAIL because the state module does not exist.

- [ ] **Step 4: Implement the state CLI and minimal SKILL.md**

The skill description must trigger for end-to-end Pixsembly requests and resuming `.pixsembly` projects. The body must contain the ordered stage table, the two approval gates, explicit automatic-mode recording, arbitrary-stage entry, and a rule to load exactly one next specialist skill.

- [ ] **Step 5: Verify GREEN and behavior compliance**

Run: `rtk python3 -m unittest tests.test_orchestrator tests.test_skill_layout -v`  
Expected: PASS. Rerun the exact scenario with the skill loaded and record the result in `with-skill.md`; it must pause at the approval gate and select only the correct next stage.

- [ ] **Step 6: Commit**

```bash
rtk git add skills/using-pixsembly tests/test_orchestrator.py tests/skill_behavior/using-pixsembly
rtk git commit -m "feat: add Pixsembly orchestration skill"
```

### Task 3: `writing-design-prompts`

**Files:**
- Create: `skills/writing-design-prompts/SKILL.md`
- Create: `skills/writing-design-prompts/scripts/design_prompts.py`
- Create: `skills/writing-design-prompts/templates/screen-prompt.md`
- Create: `tests/test_design_pipeline.py`
- Create: `tests/skill_behavior/writing-design-prompts/{scenario,baseline,with-skill}.md`

**Interfaces:**
- Consumes: user requirement JSON and optional reference-image metadata.
- Produces: `.pixsembly/design/brief.json`, `.pixsembly/design/prompts/<screen-id>.md`, and `render_screen_prompt(brief: dict, screen: dict) -> str`.

- [ ] **Step 1: Establish RED behavior baseline**

Use a requirement that contains business purpose and a reference screenshot but omits style and real data. The baseline failure is acceptable only if it guesses functionality, writes pixel-level layout directives, uses placeholders, or fails to identify protected reference regions. Record the verbatim output.

- [ ] **Step 2: Add failing tests**

Tests require validated brief fields `project`, `screens`, `mode`, `references`; reject unsafe screen IDs; require real example content in prompts; cap prompt length at 800 Chinese characters or equivalent; and ensure reference protection instructions precede creative instructions.

- [ ] **Step 3: Verify RED**

Run: `rtk python3 -m unittest tests.test_design_pipeline -v`  
Expected: FAIL because `design_prompts.py` does not exist.

- [ ] **Step 4: Implement renderer and skill**

Provide `init` and `write-prompts` CLI commands. The skill asks only for missing business-critical information, writes the brief before prompts, uses real examples, HEX colors, and avoids pixel-level layout specifications.

- [ ] **Step 5: Verify GREEN and rerun behavior scenario**

Run: `rtk python3 -m unittest tests.test_design_pipeline tests.test_skill_layout -v`  
Expected: PASS. The with-skill scenario must produce a brief first and ask for missing business meaning rather than inventing it.

- [ ] **Step 6: Commit**

```bash
rtk git add skills/writing-design-prompts tests/test_design_pipeline.py tests/skill_behavior/writing-design-prompts
rtk git commit -m "feat: add UI design prompt skill"
```

### Task 4: `generating-ui-mockups`

**Files:**
- Create: `skills/generating-ui-mockups/SKILL.md`
- Create: `skills/generating-ui-mockups/scripts/generate_image.py`
- Create: `skills/generating-ui-mockups/scripts/image_providers.py`
- Create: `skills/generating-ui-mockups/scripts/ask_draw.sh`
- Modify: `tests/test_image_providers.py`
- Create: `tests/test_mockup_generation.py`
- Create: `tests/skill_behavior/generating-ui-mockups/{scenario,baseline,with-skill}.md`

**Interfaces:**
- Consumes: design prompt files and optional reference images.
- Produces: `.pixsembly/design/mockups/<screen-id>/<revision>.png`, generation metadata JSON, and manifest output records.

- [ ] **Step 1: Establish RED behavior baseline**

Use a two-screen request requiring a shared sidebar. Record whether the baseline launches both generations concurrently, loses reference continuity, or fails to persist provider metadata.

- [ ] **Step 2: Add failing tests and retarget existing provider tests**

Import provider code from the canonical skill path. Require alias resolution for `gpt-image-2` and `nano-banana-v2`, Right Code routing when `OPENAI_SUB_*` is configured, output metadata, sequential multi-screen command order, and no secret values in error text.

- [ ] **Step 3: Verify RED**

Run: `rtk python3 -m unittest tests.test_image_providers tests.test_mockup_generation -v`  
Expected: FAIL until canonical files exist and sequencing is implemented.

- [ ] **Step 4: Migrate the provider implementation and add orchestration**

Move—not import—the existing provider implementation into this skill. Keep environment lookup, model aliases, reference handling, metadata files, and redaction. Add `generate-set` that runs screens serially and uses the previous approved/generated screen as an optional consistency reference.

- [ ] **Step 5: Verify GREEN and behavior compliance**

Run: `rtk python3 -m unittest tests.test_image_providers tests.test_mockup_generation tests.test_skill_layout -v`  
Expected: PASS. The with-skill scenario must explicitly serialize screens.

- [ ] **Step 6: Commit**

```bash
rtk git add skills/generating-ui-mockups tests/test_image_providers.py tests/test_mockup_generation.py tests/skill_behavior/generating-ui-mockups
rtk git commit -m "feat: add UI mockup generation skill"
```

### Task 5: `planning-image-assets`

**Files:**
- Create: `skills/planning-image-assets/SKILL.md`
- Create: `skills/planning-image-assets/scripts/asset_plan.py`
- Create: `tests/test_asset_pipeline.py`
- Create: `tests/skill_behavior/planning-image-assets/{scenario,baseline,with-skill}.md`
- Preserve but exclude from plugin discovery: `.codex/skills/pixsembly-cut/` (contains pre-existing working-tree changes and is migration evidence)

**Interfaces:**
- Consumes: confirmed mockup paths plus optional user include/exclude directives.
- Produces: `.pixsembly/assets/assets-plan.json`, reference crops, human review list, and `propose`, `import`, `review`, `crop-refs` CLI commands.

- [ ] **Step 1: Establish RED behavior baseline**

Use a dashboard containing normal cards, a logo, a glass hero object, and a chart. The baseline must expose over-splitting of ordinary UI, missing user-mandated assets, or direct use of crops as final assets.

- [ ] **Step 2: Add failing plan tests**

Port relevant existing tests but change imports to the canonical skill module. Add explicit tests combining AI candidates with user-required and user-forbidden elements, ensuring user constraints win; ensure only confirmed assets can be cropped downstream; and preserve source checksum checks.

- [ ] **Step 3: Verify RED**

Run: `rtk python3 -m unittest tests.test_asset_pipeline -v`  
Expected: FAIL because canonical planning module does not exist.

- [ ] **Step 4: Implement the planning-only subset**

Extract init, candidate normalization, review, bbox validation, path validation, source verification, and reference cropping from the existing `pixsembly_assets.py`. Exclude prompt rendering, provider calls, transparency processing, and generation execution.

- [ ] **Step 5: Verify GREEN and behavior compliance**

Run: `rtk python3 -m unittest tests.test_asset_pipeline tests.test_skill_layout -v`  
Expected: PASS for planning cases. The with-skill scenario must propose only complex visual assets and visibly preserve explicit user directives.

- [ ] **Step 6: Commit**

```bash
rtk git add skills/planning-image-assets tests/test_asset_pipeline.py tests/skill_behavior/planning-image-assets
rtk git commit -m "feat: split standalone asset planning skill"
```

### Task 6: `writing-asset-prompts`

**Files:**
- Create: `skills/writing-asset-prompts/SKILL.md`
- Create: `skills/writing-asset-prompts/scripts/asset_prompts.py`
- Create: `skills/writing-asset-prompts/templates/{transparent,opaque}.md`
- Modify: `tests/test_asset_pipeline.py`
- Create: `tests/skill_behavior/writing-asset-prompts/{scenario,baseline,with-skill}.md`

**Interfaces:**
- Consumes: confirmed entries from `assets-plan.json` and reference-crop paths.
- Produces: `.pixsembly/assets/prompts/<screen-id>/<asset-id>.md` and prompt checksums.

- [ ] **Step 1: Establish RED behavior baseline**

Use a transparent glass asset containing internal white highlights. Record whether the baseline asks for a complete UI, omits a flat key-color requirement, or removes legitimate internal whites.

- [ ] **Step 2: Add failing tests**

Require one prompt per confirmed asset, skip proposed/rejected assets, use opaque template for full-bleed assets, include key color only for transparent assets, and include the exact anti-fringe constraints without forbidding internal white highlights.

- [ ] **Step 3: Verify RED**

Run: `rtk python3 -m unittest tests.test_asset_pipeline.AssetPromptTests -v`  
Expected: FAIL because prompt module and templates do not exist.

- [ ] **Step 4: Implement renderer and skill**

Extract prompt rendering from the former combined CLI. `write-prompts` validates plan schema and approval before writing atomically and updating only assets-manifest output records.

- [ ] **Step 5: Verify GREEN and behavior compliance**

Run: `rtk python3 -m unittest tests.test_asset_pipeline tests.test_skill_layout -v`  
Expected: PASS. The with-skill output must isolate only the subject and preserve internal white details.

- [ ] **Step 6: Commit**

```bash
rtk git add skills/writing-asset-prompts tests/test_asset_pipeline.py tests/skill_behavior/writing-asset-prompts
rtk git commit -m "feat: add standalone asset prompt skill"
```

### Task 7: `generating-image-assets`

**Files:**
- Create: `skills/generating-image-assets/SKILL.md`
- Create: `skills/generating-image-assets/scripts/generate_image.py`
- Create: `skills/generating-image-assets/scripts/image_providers.py`
- Create: `skills/generating-image-assets/scripts/generate_assets.py`
- Modify: `tests/test_asset_pipeline.py`
- Create: `tests/skill_behavior/generating-image-assets/{scenario,baseline,with-skill}.md`

**Interfaces:**
- Consumes: confirmed asset prompts and reference crops.
- Produces: `.pixsembly/assets/raw/<screen-id>/<asset-id>.png`, metadata JSON, and generation states.

- [ ] **Step 1: Establish RED behavior baseline**

Use two confirmed assets and one rejected asset. Record whether the baseline generates the rejected asset, uses the full mockup instead of the crop, or hides model/provider metadata.

- [ ] **Step 2: Add failing tests**

Require dry-run command reporting, confirmed-only generation, reference-crop selection, raw output path confinement, bounded retry state, failure persistence without traceback leakage, and no post-processing command.

- [ ] **Step 3: Verify RED**

Run: `rtk python3 -m unittest tests.test_asset_pipeline.AssetGenerationTests -v`  
Expected: FAIL because asset generation module does not exist.

- [ ] **Step 4: Implement self-contained provider and generation modules**

Copy the provider implementation into this skill rather than importing another skill. `generate-assets` reads public plan/prompt contracts, constructs provider requests, records `generating|generated_raw|failed`, and never performs alpha conversion.

- [ ] **Step 5: Verify GREEN and behavior compliance**

Run: `rtk python3 -m unittest tests.test_asset_pipeline tests.test_skill_layout -v`  
Expected: PASS. The with-skill scenario must generate only the two confirmed raw assets.

- [ ] **Step 6: Commit**

```bash
rtk git add skills/generating-image-assets tests/test_asset_pipeline.py tests/skill_behavior/generating-image-assets
rtk git commit -m "feat: add standalone image asset generation skill"
```

### Task 8: `preparing-transparent-assets`

**Files:**
- Create: `skills/preparing-transparent-assets/SKILL.md`
- Create: `skills/preparing-transparent-assets/scripts/prepare_image_asset.py`
- Modify: `tests/test_asset_pipeline.py`
- Create: `tests/fixtures/assets/{key-color,white-highlight,opaque}.png`
- Create: `tests/skill_behavior/preparing-transparent-assets/{scenario,baseline,with-skill}.md`

**Interfaces:**
- Consumes: raw asset image and approved `background_strategy`.
- Produces: `.pixsembly/assets/prepared/<screen-id>/<asset-id>.png` plus post-process metadata.

- [ ] **Step 1: Establish RED behavior baseline**

Use a white glass object on a removable solid background. Record whether the baseline globally removes white, leaves a colored fringe, or forces an opaque background through transparency.

- [ ] **Step 2: Add failing pixel-level tests**

Assert key-color corners become alpha zero, internal white highlight stays alpha above 240, edge chroma is below a fixed tolerance, transparent output is trimmed with requested padding, and opaque input is copied without alpha conversion.

- [ ] **Step 3: Verify RED**

Run: `rtk python3 -m unittest tests.test_asset_pipeline.TransparentPreparationTests -v`  
Expected: FAIL before canonical processor and fixtures exist.

- [ ] **Step 4: Migrate and tighten deterministic processing**

Move key-color conversion, conservative white-to-alpha, edge contraction, alpha trim, and padding into the skill. CLI requires an explicit strategy from the plan; it cannot guess white removal.

- [ ] **Step 5: Verify GREEN and behavior compliance**

Run: `rtk python3 -m unittest tests.test_asset_pipeline tests.test_skill_layout -v`  
Expected: PASS including pixel assertions. The with-skill scenario must choose key-color processing and preserve internal whites.

- [ ] **Step 6: Commit**

```bash
rtk git add skills/preparing-transparent-assets tests/test_asset_pipeline.py tests/fixtures/assets tests/skill_behavior/preparing-transparent-assets
rtk git commit -m "feat: add transparent asset preparation skill"
```

### Task 9: `extracting-ui-ir`

**Files:**
- Create: `skills/extracting-ui-ir/SKILL.md`
- Create: `skills/extracting-ui-ir/scripts/write_ui_ir.py`
- Create: `skills/extracting-ui-ir/references/ui-ir-authoring.md`
- Create: `tests/test_ui_ir.py`
- Create: `tests/skill_behavior/extracting-ui-ir/{scenario,baseline,with-skill}.md`

**Interfaces:**
- Consumes: confirmed mockup metadata, prepared-asset plan, and an agent-produced IR candidate.
- Produces: `.pixsembly/ui-ir/screens/<screen-id>.json`.

- [ ] **Step 1: Establish RED behavior baseline**

Use a responsive marketing page with one decorative layered hero and normal card flow. Record whether the baseline emits framework code, absolute-positions the entire page, omits asset IDs, or mixes validation corrections into extraction.

- [ ] **Step 2: Add failing writer tests**

Require stable component IDs, design tokens, viewport, responsive rules, asset bindings to prepared paths, source evidence, and atomic schema-shaped JSON. Reject duplicate IDs and asset references absent from the plan.

- [ ] **Step 3: Verify RED**

Run: `rtk python3 -m unittest tests.test_ui_ir.UiIrWriterTests -v`  
Expected: FAIL because writer does not exist.

- [ ] **Step 4: Implement writer and authoring skill**

The skill tells the agent to describe semantic component trees and constraints, using absolute positioning only for true layers. The CLI accepts candidate JSON, normalizes paths, verifies asset bindings, and writes the versioned IR without generating code.

- [ ] **Step 5: Verify GREEN and behavior compliance**

Run: `rtk python3 -m unittest tests.test_ui_ir tests.test_skill_layout -v`  
Expected: PASS. The with-skill scenario must emit IR, not React/Vue/HTML.

- [ ] **Step 6: Commit**

```bash
rtk git add skills/extracting-ui-ir tests/test_ui_ir.py tests/skill_behavior/extracting-ui-ir
rtk git commit -m "feat: add UI IR extraction skill"
```

### Task 10: `validating-ui-ir`

**Files:**
- Create: `skills/validating-ui-ir/SKILL.md`
- Create: `skills/validating-ui-ir/scripts/validate_ui_ir.py`
- Modify: `tests/test_ui_ir.py`
- Create: `tests/skill_behavior/validating-ui-ir/{scenario,baseline,with-skill}.md`

**Interfaces:**
- Consumes: UI IR and public schemas.
- Produces: `.pixsembly/ui-ir/validation/<screen-id>.json`; CLI exits zero only when valid.

- [ ] **Step 1: Establish RED behavior baseline**

Use IR with a duplicate component ID, a missing token, and a nonexistent prepared asset. Record whether the baseline silently repairs design data, reports only the first error, or accepts invalid IR.

- [ ] **Step 2: Add failing semantic-validation tests**

Require all three errors in one report, unsupported-version rejection, bounds checks, breakpoint ordering, unique IDs, existing asset paths, valid token references, and no mutation of the input file.

- [ ] **Step 3: Verify RED**

Run: `rtk python3 -m unittest tests.test_ui_ir.UiIrValidationTests -v`  
Expected: FAIL because validator does not exist.

- [ ] **Step 4: Implement validator and skill**

Return errors as `{code, message, path, retryable, owner_stage}`. The skill routes invalid IR back to `extracting-ui-ir`; it never invents a corrected design.

- [ ] **Step 5: Verify GREEN and behavior compliance**

Run: `rtk python3 -m unittest tests.test_ui_ir tests.test_skill_layout -v`  
Expected: PASS. The with-skill scenario must report all errors and preserve the source IR checksum.

- [ ] **Step 6: Commit**

```bash
rtk git add skills/validating-ui-ir tests/test_ui_ir.py tests/skill_behavior/validating-ui-ir
rtk git commit -m "feat: add UI IR validation skill"
```

### Task 11: `generating-frontend`

**Files:**
- Create: `skills/generating-frontend/SKILL.md`
- Create: `skills/generating-frontend/scripts/generate_frontend.py`
- Create: `skills/generating-frontend/templates/react/component.tsx.tpl`
- Create: `skills/generating-frontend/templates/vue/component.vue.tpl`
- Create: `skills/generating-frontend/templates/html/page.html.tpl`
- Create: `skills/generating-frontend/references/adapter-contract.md`
- Create: `tests/test_frontend_generation.py`
- Create: `tests/skill_behavior/generating-frontend/{scenario,baseline,with-skill}.md`

**Interfaces:**
- Consumes: validated UI IR and optional correction instructions.
- Produces: files in the authorized target project plus `.pixsembly/frontend/generation-report.json`.
- Produces: `detect_stack(project_root: Path) -> str | None`, `select_adapter(project_root: Path, explicit: str | None) -> str`, `generate(ir: dict, target: Path, adapter: str, corrections: dict | None) -> list[Path]`.

- [ ] **Step 1: Establish RED behavior baseline**

Use an existing Vue project while the request says only “generate the page.” Record whether the baseline asks the user to choose technical details unnecessarily, creates React, or rewrites the source IR.

- [ ] **Step 2: Add failing adapter tests**

Test explicit choice precedence; React/Vue detection from package dependencies; static HTML fallback only for empty authorized targets; ambiguous mixed-stack result `None`; generated asset paths; responsive CSS; no absolute positioning for normal flow; correction application; and refusal to overwrite unowned files without `--overwrite`.

- [ ] **Step 3: Verify RED**

Run: `rtk python3 -m unittest tests.test_frontend_generation -v`  
Expected: FAIL because frontend generator does not exist.

- [ ] **Step 4: Implement internal adapters**

Use a small standard-library template renderer with explicit placeholder substitution and no Jinja dependency. Generate semantic components and CSS variables from tokens. Report every created, updated, skipped, and conflicted path.

- [ ] **Step 5: Verify GREEN and behavior compliance**

Run: `rtk python3 -m unittest tests.test_frontend_generation tests.test_skill_layout -v`  
Expected: PASS for React, Vue, and HTML through the single public skill. The with-skill scenario must auto-detect Vue without exposing adapter skills.

- [ ] **Step 6: Commit**

```bash
rtk git add skills/generating-frontend tests/test_frontend_generation.py tests/skill_behavior/generating-frontend
rtk git commit -m "feat: add framework-neutral frontend generation skill"
```

### Task 12: `verifying-visual-fidelity`

**Files:**
- Create: `skills/verifying-visual-fidelity/SKILL.md`
- Create: `skills/verifying-visual-fidelity/scripts/compare_mockup.py`
- Create: `skills/verifying-visual-fidelity/scripts/verification_loop.py`
- Create: `skills/verifying-visual-fidelity/scripts/capture_page.sh`
- Create: `tests/test_visual_fidelity.py`
- Create: `tests/fixtures/visual/{reference,matching,shifted}.png`
- Create: `tests/skill_behavior/verifying-visual-fidelity/{scenario,baseline,with-skill}.md`

**Interfaces:**
- Consumes: confirmed mockup, rendered screenshot, viewport, prior scores.
- Produces: `.pixsembly/verification/runs/<run-id>/{candidate,diff,heatmap,report}.<ext>` and structured correction JSON.
- Produces: `compare(reference: Path, candidate: Path) -> dict`, `should_stop(history: list[dict], max_iterations: int, threshold: float) -> dict`.

- [ ] **Step 1: Establish RED behavior baseline**

Use a visibly shifted but otherwise similar screenshot. Record whether the baseline declares completion without measurement, edits code directly, or loops without a terminal condition.

- [ ] **Step 2: Add failing comparison and stop-condition tests**

Require exact-match score 1.0, shifted image score below threshold, heatmap output, categorized geometry/color/asset differences, pass stop, max-iteration stop, two-round no-improvement stop, and user-decision stop.

- [ ] **Step 3: Verify RED**

Run: `rtk python3 -m unittest tests.test_visual_fidelity -v`  
Expected: FAIL because verifier and fixtures do not exist.

- [ ] **Step 4: Migrate comparison code and add loop policy**

Move image loading, size normalization, RMS/mean-absolute metrics, and heatmap creation from the root comparison script. Keep correction output separate from frontend modification. `capture_page.sh` accepts URL, viewport, and output path and reports a clear missing-browser dependency error.

- [ ] **Step 5: Verify GREEN and behavior compliance**

Run: `rtk python3 -m unittest tests.test_visual_fidelity tests.test_skill_layout -v`  
Expected: PASS. The with-skill scenario must measure, report, and stop rather than edit code.

- [ ] **Step 6: Commit**

```bash
rtk git add skills/verifying-visual-fidelity tests/test_visual_fidelity.py tests/fixtures/visual tests/skill_behavior/verifying-visual-fidelity
rtk git commit -m "feat: add visual fidelity verification skill"
```

### Task 13: Cross-Skill Contract and End-to-End Tests

**Files:**
- Create: `tests/test_end_to_end.py`
- Create: `tests/fixtures/workflow/requirement.json`
- Create: `tests/fixtures/workflow/mockup.png`
- Create: `tests/fixtures/workflow/candidates.json`
- Create: `tests/fixtures/workflow/ui-ir.json`
- Create: `tests/fakes/fake_image_provider.py`
- Modify: all stage manifests or CLIs exposed by earlier tasks when integration failures prove a mismatch.

**Interfaces:**
- Consumes: every public CLI and schema from Tasks 1–12.
- Produces: deterministic proof of interactive, automatic, resume, stale, arbitrary-entry, and visual-loop behavior.

- [ ] **Step 1: Write failing workflow tests**

Test these exact flows:

1. Interactive run pauses at both approval gates and continues only after recorded user approval.
2. Automatic run records automation approvals and reaches frontend verification without prompting.
3. Interrupted raw-asset generation resumes only missing outputs.
4. A changed mockup checksum marks assets, UI IR, frontend, and verification stale.
5. A user-provided confirmed mockup starts at asset planning without design generation.
6. A prepared asset plus valid UI IR starts at frontend generation.
7. Visual verification passes on matching output and returns corrections on shifted output.

- [ ] **Step 2: Run and verify RED**

Run: `rtk python3 -m unittest tests.test_end_to_end -v`  
Expected: at least one contract mismatch or missing fixture causes failure before integration fixes.

- [ ] **Step 3: Fix only proven integration mismatches**

Align field names, exit codes, and manifest revisions with schemas. Do not add new workflow stages or merge skill responsibilities.

- [ ] **Step 4: Run focused and full suites**

Run: `rtk python3 -m unittest tests.test_end_to_end -v`  
Expected: PASS.  
Run: `rtk python3 -m unittest discover -s tests -v`  
Expected: all tests PASS with no traceback or secret output.

- [ ] **Step 5: Commit**

```bash
rtk git add tests skills schemas scripts .codex-plugin .claude-plugin
rtk git commit -m "test: verify Pixsembly skill workflow"
```

### Task 14: Installation, Documentation, and Completion Audit

**Files:**
- Modify: `README.md`
- Create: `docs/artifact-contracts.md`
- Create: `scripts/verify_plugin.py`
- Modify: `.gitignore`
- Remove after migration: obsolete root skill/tool copies only when their contents are canonical elsewhere and unrelated user changes are preserved.

**Interfaces:**
- Produces: `scripts/verify_plugin.py` exit zero only when plugin manifests, eleven skills, schemas, executability, and isolation rules pass.

- [ ] **Step 1: Add failing installation assertions**

Extend `tests/test_skill_layout.py` to require exactly the eleven approved skill names, reject root `draw-ui` as an installed skill, verify both plugin manifests, verify every SKILL.md frontmatter, ensure referenced scripts exist, and scan Python/shell files for imports or paths into sibling skill directories.

- [ ] **Step 2: Run and verify RED**

Run: `rtk python3 -m unittest tests.test_skill_layout -v`  
Expected: FAIL until documentation, ignore rules, verifier, and final layout match.

- [ ] **Step 3: Complete installation surface**

Document install, end-to-end usage, arbitrary-stage entry, interactive/automatic modes, artifact locations, provider configuration without secrets, frontend generation, and visual verification. Add `.superpowers/` and generated `.pixsembly/` workspaces to appropriate ignore guidance without ignoring canonical fixtures.

- [ ] **Step 4: Run installation verifier and all tests**

Run: `rtk python3 scripts/verify_plugin.py`  
Expected: `Pixsembly plugin verified: 11 skills`.  
Run: `rtk python3 -m unittest discover -s tests -v`  
Expected: all tests PASS.  
Run: `rtk git diff --check`  
Expected: no output.

- [ ] **Step 5: Requirement-by-requirement completion audit**

Check the design specification's nine completion criteria against files and command output. Explicitly verify the two approval modes, asset cutout pixel fixtures, three internal frontend adapters, four visual-loop terminal conditions, and preservation of unrelated working-tree changes.

- [ ] **Step 6: Commit**

```bash
rtk git add README.md docs/artifact-contracts.md scripts/verify_plugin.py .gitignore tests/test_skill_layout.py
rtk git commit -m "docs: complete Pixsembly plugin installation"
```
