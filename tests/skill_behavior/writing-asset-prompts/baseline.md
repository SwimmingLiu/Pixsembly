# Baseline result (without `writing-asset-prompts`)

## Verbatim response

> ```text
> Use case: background-extraction
> Asset type: reusable isolated UI asset with transparent-background post-processing
> Input images: dashboard.png — edit target and visual reference
>
> Primary request: Extract and recreate only the transparent glass orb from dashboard.png as a standalone isolated asset. Preserve its original shape, proportions, transparency, refraction, subtle tint, and internal details.
>
> Scene/backdrop: perfectly flat solid #00FF00 chroma-key background.
> Subject: one centered glass orb, fully visible with generous padding.
> Materials/textures: transparent polished glass; preserve the deliberate opaque white specular highlights and the thin white etched star details inside the orb as real subject details.
> Composition/framing: isolated close-up asset only; no crop of the orb; no dashboard, UI panels, text, icons, controls, or surrounding scene.
> Lighting/mood: retain the orb’s original clean reflective appearance, but do not create any background reflection or shadow.
>
> Constraints: clean, crisp antialiased silhouette suitable for chroma-key removal; keep white highlights and white etched stars fully opaque and unchanged—do not treat white details as background, transparency, or removable spill. Maintain clean glass edges with no green contamination, color spill, fringe, halo, glow, or matte outline.
> Avoid: #00FF00 anywhere inside the orb; cast shadows, contact shadows, floor plane, gradients, texture, reflections in the background, extra objects, UI, text, watermark.
> ```

## Baseline analysis

The fresh control is semantically compliant. It does not request a complete UI, it supplies a flat key color, and it explicitly preserves legitimate internal white highlights and etched stars while prohibiting spill/fringes/halos. Those anticipated semantic failures are therefore N/A rather than fabricated.

The actual gap is operational and contractual: the response does not validate a persisted approved `assets-plan.json` and strict manifest approval tuple, render exactly one immutable file per confirmed asset, skip proposed/rejected entries, select opaque behavior for full-bleed assets, or atomically record prompt checksums in the assets manifest.
