# Pixsembly Skill Suite Design

Date: 2026-07-12  
Status: Approved  
Scope: Pixsembly plugin architecture, artifact contracts, orchestration, installation, and verification

## 1. Purpose

Pixsembly turns a product requirement into a confirmed UI mockup, separates complex visual elements into reusable image assets, reconstructs the design as a framework-neutral UI intermediate representation, generates frontend code, and verifies the rendered result against the design.

The repository will ship one orchestration skill and ten specialist skills. The root `draw-ui` skill is reference material from an earlier experiment and is not part of the Pixsembly skill suite.

The design follows four principles:

1. Each specialist skill owns one kind of artifact.
2. Specialist skills never invoke or import one another.
3. Skills communicate only through versioned files under `.pixsembly/`.
4. Only the orchestration skill knows the complete workflow.

## 2. Skill Inventory

### 2.1 `using-pixsembly`

The user-facing orchestration entrypoint. It detects the current workflow stage, validates prerequisites, selects the next specialist skill, manages interactive and automatic modes, records approvals, resumes interrupted runs, and controls the visual-verification loop.

It does not create prompts, images, UI IR, or frontend code.

### 2.2 `writing-design-prompts`

Converts requirements and optional reference images into a structured design brief and one image-generation prompt per screen. It captures product intent, real example content, style, protected reference regions, target viewport, and cross-screen consistency requirements.

It writes prompts but never invokes an image provider.

### 2.3 `generating-ui-mockups`

Consumes approved design prompts and generates complete UI mockup images. It supports reference images, provider selection, generation metadata, and sequential generation for visually consistent multi-screen sets.

It does not identify or generate standalone assets.

### 2.4 `planning-image-assets`

Produces the reviewed plan of visual elements that should become standalone image assets. Candidates can come from autonomous design analysis, explicit user selection, or both. Each candidate records its screen, bounding box, category, rationale, transparency strategy, and review state.

It creates the plan but does not write generation prompts or generate images.

### 2.5 `writing-asset-prompts`

Produces a separate prompt for every confirmed asset. Prompts use the reviewed plan and reference crop, describe only the standalone subject, preserve visual style and proportions, and encode opaque or transparent-background requirements. Transparent prompts forbid sticker outlines, white borders, halos, matting fringes, and key colors inside the subject.

It never invokes an image provider or removes backgrounds.

### 2.6 `generating-image-assets`

Consumes confirmed asset prompts and generates raw standalone images through a provider-neutral interface. It records model, provider, dimensions, reference inputs, and generation metadata.

It does not decide which assets exist or perform transparency post-processing.

### 2.7 `preparing-transparent-assets`

Converts raw generated images into frontend-ready assets. Depending on the plan, it performs key-color removal, conservative white-to-alpha conversion, edge-color cleanup, alpha contraction, trimming, and safe padding. Opaque assets pass through without forced transparency.

This skill is deterministic image processing and does not call a generative model.

### 2.8 `extracting-ui-ir`

Analyzes confirmed mockups and prepared assets to produce framework-neutral UI IR. The IR describes pages, component trees, layout constraints, design tokens, text, asset bindings, responsive rules, states, and interactions.

It does not generate React, Vue, or HTML code.

### 2.9 `validating-ui-ir`

Validates UI IR against its JSON Schema and semantic invariants. It checks schema versions, unique identifiers, asset existence, token references, layout bounds, responsive breakpoints, and component relationships. It writes a separate validation report and does not silently change design intent.

### 2.10 `generating-frontend`

Generates high-fidelity frontend code from validated UI IR. React, Vue, and static HTML are internal adapters rather than user-visible skills. Adapter selection follows this order:

1. Honor an explicit user choice.
2. Detect an existing project's package files, build configuration, and source structure.
3. Ask only when the stack remains ambiguous.

The skill consumes UI IR as authoritative input. It does not reinterpret the original mockup or modify UI IR.

### 2.11 `verifying-visual-fidelity`

Renders the generated page at specified viewports and compares screenshots against confirmed mockups. It writes comparison images, heatmaps, scores, categorized differences, and structured correction instructions.

It reports differences but never edits frontend code directly. The orchestrator sends correction instructions back to `generating-frontend`.

## 3. Workflow and Approval Gates

The main workflow is:

1. Requirements to design prompts.
2. Design prompts to mockup images.
3. Mockup approval gate.
4. Confirmed mockups to asset plan.
5. Asset-plan approval gate.
6. Confirmed assets to asset prompts.
7. Asset prompts to raw images.
8. Raw images to prepared assets.
9. Mockups and prepared assets to UI IR.
10. UI IR validation.
11. Validated UI IR to frontend code.
12. Rendered code to visual-verification report.
13. Correction loop until a terminal condition is reached.

### 3.1 Interactive Mode

Interactive mode is the default. The orchestrator pauses after mockup generation and after asset-plan generation. The user can confirm, reject, revise, add, or regenerate items. Other deterministic stages continue without unnecessary confirmation.

### 3.2 Automatic Mode

Automatic mode is enabled only by explicit user choice. The orchestrator selects a mockup using configured quality rules and confirms asset candidates using the split policy. Every automated approval is recorded as `approved_by: automation`; it is never represented as user approval.

Automatic mode still pauses for missing required input, destructive overwrite requests, unresolved design ambiguity, unsafe transparency choices, or repeated failures.

### 3.3 Visual Correction Loop

The loop is:

`generating-frontend` → browser screenshot → `verifying-visual-fidelity` → structured corrections → `generating-frontend`.

It stops when any of these conditions is true:

- the configured quality threshold is met;
- the maximum iteration count is reached;
- consecutive iterations show no material improvement;
- the remaining difference requires a user design decision;
- rendering or generation encounters a non-recoverable failure.

## 4. Artifact Contract

`.pixsembly/` is the only persistent workflow handoff surface:

```text
.pixsembly/
├── project.json
├── design/
│   ├── manifest.json
│   ├── brief.json
│   ├── prompts/
│   └── mockups/
├── assets/
│   ├── manifest.json
│   ├── assets-plan.json
│   ├── refs/
│   ├── prompts/
│   ├── raw/
│   └── prepared/
├── ui-ir/
│   ├── manifest.json
│   ├── screens/
│   └── validation/
├── frontend/
│   ├── manifest.json
│   └── generation-report.json
└── verification/
    ├── manifest.json
    └── runs/<run-id>/
```

Full user-provided source images are referenced from their original paths and are not copied permanently into `.pixsembly/`. Reference crops and generated derivatives are permitted.

Frontend source remains in the user's target project. `.pixsembly/frontend/` stores paths, checksums, adapter selection, and generation reports rather than a duplicate source tree.

### 4.1 Manifest Envelope

Each stage manifest uses a common envelope:

```json
{
  "schema_version": "1.0",
  "stage": "assets",
  "status": "awaiting_approval",
  "mode": "interactive",
  "revision": 3,
  "inputs": [{"path": "design/mockups/home.png", "sha256": "sha256:..."}],
  "outputs": [{"path": "assets/assets-plan.json", "sha256": "sha256:..."}],
  "approval": {"required": true, "status": "pending", "approved_by": null},
  "errors": [],
  "created_by": "planning-image-assets"
}
```

Supported lifecycle states are `not_started`, `running`, `awaiting_approval`, `completed`, `failed`, and `stale`. Stage-specific artifacts may define additional item states through their own versioned schemas.

### 4.2 Ownership

Each artifact has one writer. Consumers may read artifacts only through their published schemas. A specialist skill may not:

- import scripts from another skill directory;
- read another skill's temporary working directory;
- depend on conversation history as the sole source of required data;
- modify an upstream artifact;
- let a framework adapter modify UI IR or the asset plan.

All skills may consume the stable public schemas shipped by the plugin.

### 4.3 Resumption and Invalidation

The orchestrator finds the earliest incomplete stage from manifest states. Before reusing an output, it verifies input paths, input checksums, output paths, and output checksums.

Unchanged valid inputs allow reuse. Changed inputs mark the directly affected stage and all dependent downstream stages `stale`. Files are retained for audit and possible rollback. A retry creates a new revision rather than erasing failure history.

## 5. Error Handling

Errors are structured in manifests with a stable code, message, retryability, owning stage, and relevant paths.

- Transient provider timeouts, browser readiness failures, and temporary locks are retried with bounded backoff.
- Broken transparency, missing asset references, and invalid IR return to the immediate producing stage.
- Design ambiguity, absence of a safe key color, and ambiguous target stacks require user input in interactive mode.
- Existing user source files and explicit export targets are not overwritten without authorization.
- Partial writes use temporary files followed by atomic replacement where supported.

## 6. UI IR

UI IR is versioned JSON and is the sole authoritative input to frontend generation. The first schema version includes:

- project and screen metadata;
- viewport and responsive breakpoints;
- normalized design tokens;
- component tree with stable IDs;
- layout mode and constraints;
- typography and content;
- visual styles and states;
- prepared asset bindings;
- interactions and navigation;
- reconstruction confidence and source references.

Coordinates may be recorded as evidence from the mockup, but generated layouts should use constraints and normal document flow wherever possible. Absolute positioning is reserved for genuinely layered or decorative composition.

## 7. Repository and Installation Layout

The repository follows a plugin layout similar to Superpowers:

```text
Pixsembly/
├── skills/
│   ├── using-pixsembly/
│   ├── writing-design-prompts/
│   ├── generating-ui-mockups/
│   ├── planning-image-assets/
│   ├── writing-asset-prompts/
│   ├── generating-image-assets/
│   ├── preparing-transparent-assets/
│   ├── extracting-ui-ir/
│   ├── validating-ui-ir/
│   ├── generating-frontend/
│   └── verifying-visual-fidelity/
├── schemas/
├── tests/
├── .codex-plugin/plugin.json
├── .claude-plugin/plugin.json
└── README.md
```

Each skill is self-contained:

```text
skills/<skill-name>/
├── SKILL.md
├── scripts/
├── references/
└── templates/
```

Only directories needed by that skill are created. Platform manifests publish `./skills/`; tests and repository infrastructure are excluded from installed plugin artifacts.

The existing `pixsembly-cut` implementation is migration input. Its responsibilities will be redistributed among `planning-image-assets`, `writing-asset-prompts`, `generating-image-assets`, and `preparing-transparent-assets`. Compatibility is preserved only where it does not conflict with the approved contracts.

## 8. Testing Strategy

Skill creation follows `superpowers:writing-skills`: one skill is completed and verified before work begins on the next.

### 8.1 Skill Behavior Tests

Each skill starts with one or more baseline application or pressure scenarios run without the new skill. The observed failure establishes the RED phase. The same scenarios are rerun with the skill to verify triggering, boundaries, workflow decisions, and output shape.

### 8.2 Tool Unit Tests

Deterministic scripts have unit tests for:

- schema and manifest validation;
- checksum and stale-state propagation;
- design and asset prompt rendering;
- provider selection and request construction;
- image background removal and edge cleanup;
- UI IR validation;
- frontend stack detection and adapter selection;
- visual difference calculation and stop conditions.

### 8.3 Contract Tests

Every adjacent producer-consumer pair is tested using versioned fixtures. Tests cover compatible inputs as well as missing files, corrupted checksums, unsupported versions, stale states, invalid references, and unsafe paths.

### 8.4 Integration Tests

The full workflow is tested in both interactive and automatic modes with deterministic local fixtures, a fake image provider, and a local rendered-page fixture. Tests prove both approval gates, arbitrary-stage entry, interruption and resumption, downstream invalidation, frontend adapter selection, and visual correction-loop termination.

A real-provider smoke test may be run when configured, but it supplements rather than replaces deterministic tests and is not required for the default offline test suite.

### 8.5 Installation Tests

Installation tests verify:

- all eleven skills are discoverable;
- frontmatter names and descriptions are valid;
- manifest skill paths exist;
- required scripts are executable;
- no skill imports another skill's scripts;
- installed plugin contents match the canonical `skills/` source;
- the orchestrator can locate public schemas after installation.

## 9. Completion Criteria

The project is complete only when:

1. All eleven approved skills exist under `skills/` with valid discovery metadata.
2. Codex and Claude plugin manifests install the suite from the canonical skills directory.
3. Every skill passes its documented behavior tests and tool tests.
4. All producer-consumer contract tests pass.
5. Interactive and automatic end-to-end workflows pass.
6. Asset transparency processing is covered by image fixtures and edge assertions.
7. React, Vue, and static HTML adapters are selected internally and verified without exposing separate user-facing skills.
8. Visual verification produces a report and terminates correctly for pass, iteration limit, no improvement, and user-decision conditions.
9. Existing unrelated working-tree changes remain intact.

