# Safe Key-Color Transparency Design

## Problem

Pixsembly must generate transparent image assets without paying for an unnecessary second image-generation call and without deleting subject pixels that resemble the generated background.

The current pipeline already calls the image provider only once: `generating-image-assets` creates a raw PNG and `preparing-transparent-assets` performs local Pillow-based alpha processing. However, the contract between the two stages is incomplete:

- key-color selection is effectively a green/magenta heuristic;
- provider output is not checked against the requested flat-background contract before preparation;
- key-color removal is global, so matching subject pixels can be deleted;
- the owner and durable location of the selected color and its evidence are ambiguous.

## Decision

Introduce a versioned, immutable background contract for each confirmed transparent asset. The image is generated once against that contract, then validated and processed locally. Do not write derived color-selection results back into `assets-plan.json`.

Canonical path:

```text
.pixsembly/assets/background-contracts/<screen-id>/<asset-id>.r<revision>.json
```

The contract is owned by `writing-asset-prompts`, consumed read-only by `generating-image-assets` and `preparing-transparent-assets`, and linked by checksum from their output metadata.
Selection changes create a new positive revision; retry authority binds the failed revision and a distinct approved next revision, candidate, prompt, and contract checksum.

## Skill boundaries

### `planning-image-assets`

- Decides whether an asset needs transparency.
- Records material risks such as glass, reflection, translucency, fine hair, glow, and internal holes.
- Does not select the final key color and does not call a provider.

### `writing-asset-prompts`

- Reads the approved plan and the asset-specific reference crop.
- Scores a bounded candidate palette against crop colors and recorded material risks.
- Writes the immutable background contract.
- Renders the selected color and separation constraints into the generation prompt.
- Does not generate or modify an image.

### `generating-image-assets`

- Requires the prompt and background contract checksums to match the approved manifest.
- Calls the provider once for the normal successful path.
- Preserves the raw provider result unchanged.
- Validates whether the returned image satisfies the flat-background contract.
- On validation failure, records a bounded, explicit failure; it does not silently cut the image or silently spend another generation request.

### `preparing-transparent-assets`

- Requires a successful raw-background validation record bound to the raw checksum.
- Removes only key-color regions connected to the canvas boundary.
- Performs feathering, alpha contraction, and despill locally.
- Never calls an image provider and never changes the selected key color.

## Background contract

The public schema is closed and versioned. A representative contract is:

```json
{
  "schema_version": "1.0",
  "revision": 1,
  "screen_id": "dashboard",
  "asset_id": "glass-orb",
  "mode": "key_color",
  "selected_color": "#ff00ff",
  "threshold_delta_e": 18.0,
  "feather_delta_e": 8.0,
  "edge_contract": 1,
  "padding": 8,
  "despill": true,
  "material_risks": ["translucent", "reflection"],
  "candidates": [
    {
      "color": "#ff00ff",
      "minimum_delta_e": 47.8,
      "edge_minimum_delta_e": 52.1,
      "conflict_ratio": 0.0002,
      "score": 92.0,
      "decision": "selected",
      "reason": "largest measured separation from the reference crop"
    },
    {
      "color": "#00ff00",
      "minimum_delta_e": 6.2,
      "edge_minimum_delta_e": 4.9,
      "conflict_ratio": 0.071,
      "score": 31.0,
      "decision": "rejected",
      "reason": "reference subject contains similar green pixels"
    }
  ],
  "reference_crop": "assets/refs/dashboard/glass-orb-crop.png",
  "reference_checksum": "sha256:<digest>",
  "prompt_path": "assets/prompts/dashboard/glass-orb.md",
  "prompt_checksum": "sha256:<digest>"
}
```

`opaque` remains a separate exact variant and does not accept key-color fields. A future provider-native-alpha variant may be added only through a schema-versioned extension; it is not implicit fallback behavior.

## Candidate selection

Use a bounded high-saturation palette, initially green, magenta, cyan, blue, red, and yellow. White, gray, and low-saturation colors are excluded by default because they commonly occur in highlights, neutral materials, shadows, and antialiasing.

For every candidate, measure in Lab color space:

- minimum Delta E to crop pixels;
- minimum Delta E to crop-edge and detected subject-edge pixels;
- ratio of pixels within the proposed removal threshold;
- distance from dominant and protected colors;
- penalties for translucency, glass, reflection, glow, fine edges, and uncertain segmentation.

The deterministic score ranks candidates but does not manufacture certainty. A candidate is eligible only if all hard safety thresholds pass. Store selected and rejected candidates with numerical evidence and a reason.

If no candidate passes, stop contract production. Interactive mode requests a user decision. Automatic mode terminates with a structured `no_safe_key_color` result unless the user has explicitly authorized a bounded provider-native-alpha or regeneration policy. Automatic mode must not invent new spending authority.

## Prompt contract

The transparent prompt must state the exact selected color and require:

- one perfectly flat edge-to-edge background;
- no shadows, gradients, texture, floor plane, or lighting variation in the background;
- no selected color or perceptually similar color in the subject;
- clear silhouette separation and sufficient padding;
- no background spill, fringe, glow, or matte outline.

The prompt checksum and background-contract checksum are immutable inputs to raw generation.

## Raw-output validation

After generation and before preparation, validate the raw image without modifying it:

1. Sample all four borders and corners.
2. Measure the border-connected region within the contract's Delta E threshold.
3. Require sufficient border coverage and color uniformity.
4. Reject strong background gradients, shadows, or multiple disconnected background colors.
5. Identify suspicious key-color-like islands inside the provisional subject region.
6. Record measurements in adjacent raw metadata, bound to the raw checksum and contract checksum.

Validation produces `passed` or a structured failure such as `background_not_uniform`, `key_color_absent`, `subject_color_conflict`, or `ambiguous_boundary`. A failure never proceeds to destructive preparation.

## Safe local removal

Replace global color deletion with boundary-connected color removal:

1. Convert pixels to the comparison color space.
2. Seed a flood fill only from qualifying pixels on the four canvas boundaries.
3. Traverse neighboring pixels within the contract threshold.
4. Make only the reached background region transparent.
5. Feather pixels in a measured band adjacent to that connected region.
6. Preserve isolated matching regions inside the subject by default.
7. Apply alpha contraction, then despill newly semi-transparent edge pixels.
8. Trim and pad according to the immutable contract.

Internal holes are removed only when connected to the outer background or when supported by an explicit, validated hole rule. The processor fails if the operation removes the complete subject or violates configured subject-retention bounds.

## Retry and cost policy

The successful path uses exactly one provider image-generation request. Local analysis, validation, and alpha processing do not consume image-generation tokens.

If the raw image violates the background contract:

- interactive mode reports evidence and asks before any retry;
- automatic mode retries only when the project configuration explicitly grants a maximum retry budget and identifies the next approved candidate color;
- every provider call is recorded;
- no stage describes local transparency preparation as image generation.

## Errors and immutability

- Contract, prompt, raw image, validation record, and prepared image are checksum-linked.
- Existing immutable artifacts are never overwritten; a changed selection creates a new revision.
- Missing, stale, malformed, or checksum-mismatched contracts stop the consumer.
- Path confinement, no-follow reads, descriptor-relative publication, secret redaction, and transactional rollback remain mandatory.

## Testing

Required tests include:

- candidate ranking avoids colors present in the reference crop;
- no-safe-candidate produces a terminal structured result;
- prompt contains the exact selected color and contract checksum;
- normal successful flow makes one provider call;
- raw validator rejects non-uniform, missing, shadowed, and conflicting backgrounds;
- boundary-connected key pixels become transparent;
- isolated identical-color subject pixels remain opaque;
- internal white highlights and protected brand colors remain opaque;
- glass, antialiased edges, holes, contraction, feathering, and despill use pixel fixtures;
- failed validation never publishes a prepared artifact;
- interactive and automatic retry budgets cannot be bypassed;
- stale contract, prompt, crop, or raw checksums invalidate downstream artifacts.

## Completion criteria

The change is complete when:

1. Background contracts have a strict public schema and immutable producer/consumer contract.
2. Candidate selection is evidence-based rather than a green/magenta text heuristic.
3. Generation prompts contain the selected exact key color.
4. The successful pipeline calls the image provider once.
5. Raw output is validated before transparency processing.
6. Key-color removal is boundary-connected rather than global.
7. Subject-colored pixel fixtures prove that internal matching colors are preserved.
8. Retry behavior is explicit, bounded, mode-aware, and auditable.
9. All existing plugin, cross-skill, security, and full-suite tests continue to pass.
