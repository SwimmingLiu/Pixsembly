# Pixsembly

Pixsembly is an eleven-skill plugin that turns product requirements and visual references into confirmed UI mockups, reusable image assets, framework-neutral UI IR, frontend code, and a visual fidelity report.

## Installation

Both `.codex-plugin/plugin.json` and `.claude-plugin/plugin.json` publish the canonical `./skills/` directory for hosts that support loading a local plugin checkout. To install the suite as user-level skills instead, clone this repository and run one of the following commands from its root.

For Codex:

```bash
mkdir -p "$HOME/.codex/skills"
for skill in "$PWD"/skills/*; do
  ln -s "$skill" "$HOME/.codex/skills/$(basename "$skill")"
done
```

For Claude:

```bash
mkdir -p "$HOME/.claude/skills"
for skill in "$PWD"/skills/*; do
  ln -s "$skill" "$HOME/.claude/skills/$(basename "$skill")"
done
```

The link commands deliberately do not overwrite existing entries. Resolve any reported name conflict explicitly, then rerun the command. Do not install the root `SKILL.md`; it is the obsolete `draw-ui` experiment and is outside the Pixsembly suite.

Verify a checkout before installing it:

```bash
python3 scripts/verify_plugin.py
```

The command succeeds only when the manifests, exact eleven-skill layout, discovery metadata, public schemas, script permissions, and skill isolation checks pass.

## End-to-end usage

Ask the agent to use `using-pixsembly` with a requirement, project root, and any visual references. The orchestrator persists workflow state in the project-local `.pixsembly/` directory and selects one specialist at a time. The normal sequence is design prompts, UI mockups, asset planning and generation, transparent-asset preparation, UI IR extraction and validation, frontend generation, and visual verification.

On the successful transparent-asset path, Pixsembly makes exactly one provider image-generation request. Candidate analysis, raw-background validation, boundary-connected transparency removal, feathering, contraction, and despill are local image processing and do not call an image provider. A validation failure cannot reach preparation: interactive mode asks before retrying, while automatic mode retries only with an explicit unspent budget and approved next contract.

### Interactive mode

Interactive mode is the default. It pauses for explicit user approval after UI mockups and again after the asset plan. Approval is stored as `approved_by: user`; no downstream stage is inferred from chat history.

### Automatic mode

Automatic mode must be selected explicitly. At each approval gate the orchestrator records `approved_by: automation`, performs no specialist work in that approval action, and reevaluates persisted state before continuing.

### Arbitrary-stage entry

Start or resume at any stage by supplying the relevant approved input artifact or an existing `.pixsembly/` workspace and naming the desired outcome. `using-pixsembly` validates persisted manifests, checksums, versions, approval provenance, and prerequisites before choosing the next single action. It invalidates stale downstream work rather than silently reusing it.

An arbitrary raw-image entry is accepted only when the raw PNG and adjacent metadata are bound to a current immutable background contract and the metadata contains a passed `raw_background_validation`. An unbound raw image is never treated as preparation-ready.

## Artifacts

Workflow manifests and intermediate artifacts live under `.pixsembly/`; full user-provided mockups remain at their original paths. Generated application assets default to `assets/generated/<screen>/`, while frontend files are written only when the adapter's ownership checks permit it. See [Artifact contracts](docs/artifact-contracts.md) for schemas and stage paths.

## Provider configuration

Provider credentials are read from environment variables or a local `.env`; never put keys in prompts, manifests, logs, or committed files. Supported variables include `ZENMUX_API_KEY`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_SUB_KEY`, `OPENAI_SUB_BASE_URL`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, and `GEMINI_BASE_URL`. Provider errors redact configured secrets.

Offline tests use deterministic fixtures and do not require provider credentials.

## Frontend generation

`generating-frontend` detects React, Vue, or static HTML internally from the target project. These adapters are not separate user-facing skills. Generation accepts only canonical `.pixsembly/ui-ir/screens/<screen-id>.json` input with a strict successful validation report and a lifecycle manifest whose checksums bind both artifacts. Missing, stale, malformed, mismatched, or symlinked evidence is rejected before source generation.

Generated source is published only through no-follow, race-checked writes. Differing unowned files are rejected unless the caller explicitly authorizes `--overwrite`. Each successful run inherits the UI IR manifest mode, increments the frontend revision, records the UI IR and validation inputs, and preserves checksum-bound source evidence under `.pixsembly/frontend/history/<revision>/`; the current lifecycle manifest remains at `.pixsembly/frontend/manifest.json`.

## Visual verification

`verifying-visual-fidelity` captures the rendered page, compares it with the confirmed mockup, writes reports and corrections beneath `.pixsembly/verification/runs/`, and stops on threshold pass, iteration limit, no improvement, or a required user decision.

## Development

Run the complete offline suite with:

```bash
python3 -m unittest discover -s tests -v
```

Generated project workspaces (`.pixsembly/`) and local execution reports (`.superpowers/`) are ignored. Canonical fixtures under `tests/fixtures/` remain tracked.
