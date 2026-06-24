# Pixsembly Assets Stage Design

Date: 2026-06-24
Status: approved for spec review
Scope: second stage of the Pixsembly workflow

## Purpose

`pixsembly-assets` takes already confirmed UI design mockup images and turns the hard-to-code visual elements inside them into a reviewed asset generation plan, standalone generated image assets, and a written summary for later reconstruction.

This stage is deliberately narrow. It does not choose the final design mockup and does not reconstruct the HTML page. It prepares the visual assets that the reconstruction stage can consume.

## Inputs

- One or more already confirmed design mockup images.
- Optional user constraints:
  - elements that must be split out;
  - elements that must not be split out;
  - preferred final storage paths for generated images;
  - background/key-color preferences for transparent processing.
- Optional project metadata such as screen names, project name, and target device or canvas.

The source design images are read from their original paths. Full source images are not copied into `.pixsembly/` as persistent files. Temporary normalized copies may be created under a run-specific temp directory such as `/tmp/pixsembly-<run-id>/`.

## Outputs

All default outputs are placed under the project root's `.pixsembly/` directory so the workflow does not pollute the user's source tree.

```text
<project-root>/
  .pixsembly/
    project.json
    assets/
      assets-plan.json
      assets-review.md
      refs/
        <screen-id>/
          <asset-id>-crop.png
      asset-prompts/
        <screen-id>/
          <asset-id>.md
      generated/
        <screen-id>/
          raw/
            <asset-id>.png
          <asset-id>.png
      reports/
        assets-summary.md
```

`project.json` records project-level metadata and source image references. It stores the source image path, dimensions, and checksum; it does not store a duplicate of the full source image.

`assets-plan.json` is the machine-readable contract for this stage and for the later reconstruction stage.

`assets-review.md` is the human review document used during the approval loop.

`refs/` stores local reference crops for reviewed asset candidates. These crops are inputs to image generation and audit artifacts. They are not final assets.

`asset-prompts/` stores the generated prompt for each confirmed asset.

`generated/` stores final standalone image assets. If transparency processing is needed, `generated/<screen-id>/raw/` stores the raw model output and `generated/<screen-id>/<asset-id>.png` stores the post-processed result.

`reports/assets-summary.md` records the final decisions, generated files, commands, and reconstruction notes.

## Asset Boundary

Only elements that are expensive or unstable to recreate in HTML/CSS should enter this stage's image generation chain.

Default split candidates:

- logo marks, brand symbols, and special wordmarks;
- hero illustrations, 3D visuals, and complex decorative art;
- glassmorphism, skeuomorphic, translucent, or subtle lighting effects;
- complex decorative data visuals, integration networks, and small product mockups;
- empty-state illustrations and hand-drawn or illustration-style assets;
- AI-styled icons that cannot be reliably matched with normal SVG or icon libraries.

Default non-candidates:

- text, headings, buttons, inputs, and form controls;
- cards, tables, lists, navigation bars, and sidebars;
- common line icons that can be provided by an icon library;
- simple colors, borders, shadows, radii, and layout structures.

## Source Bounding Boxes

Each candidate may include a `source_bbox`. This is the element's rectangle in the original mockup image. It is not the generated asset canvas and does not cause the asset to be rendered at its original page position.

`source_bbox` has three uses:

- crop a reference image from the source design;
- make the review document precise enough for the user to identify the candidate;
- provide the reconstruction stage with a rough layout hint.

Example:

```json
{
  "source_bbox": {
    "x": 820,
    "y": 180,
    "width": 460,
    "height": 360,
    "purpose": "reference_crop_and_reconstruction_hint"
  }
}
```

The final generated image for that asset should contain only the hero illustration itself, with suitable padding or transparency. It should not be a full-size page image with the hero placed at `x=820, y=180`.

## Review Workflow

The stage uses a structured plan plus human review loop.

1. The user supplies one or more design mockup image paths.
2. The skill reads image dimensions, computes checksums, and prepares temporary model inputs.
3. AI analyzes each mockup and proposes only the elements that match the asset boundary.
4. The skill writes `.pixsembly/assets/assets-plan.json` and `.pixsembly/assets/assets-review.md`.
5. All new candidates start as `proposed`.
6. The user can approve, reject, edit, or add candidates over multiple review rounds.
7. The plan and review document are updated after each round.
8. Only `confirmed` candidates proceed to prompt generation and image generation.

Supported review feedback includes:

- "confirm assets 1 and 3";
- "reject asset 2";
- "asset 4 is a logo, not an illustration";
- "use black background for asset 1";
- "also split the glass sphere in the bottom-right";
- "export the final hero image to `src/assets/hero/`".

Rejected candidates remain in plan history but do not enter the final generation list.

## Plan Schema

The implementation can add fields later, but the first version must include these fields:

```json
{
  "stage": "assets",
  "status": "draft",
  "review_round": 2,
  "screens": [
    {
      "id": "home",
      "source_image": "/absolute/path/to/home.png",
      "width": 1440,
      "height": 1000,
      "checksum": "sha256:<value>",
      "assets": [
        {
          "id": "home-hero-illustration",
          "label": "Hero illustration",
          "category": "complex_illustration",
          "status": "confirmed",
          "source_bbox": {
            "x": 820,
            "y": 180,
            "width": 460,
            "height": 360,
            "purpose": "reference_crop_and_reconstruction_hint"
          },
          "rationale": "Soft 3D glass illustration is costly to recreate with CSS.",
          "background_strategy": {
            "needs_transparency": true,
            "mode": "key_color",
            "color": "#ff00ff",
            "candidate_colors": ["#00ff00", "#ff00ff", "#000000", "#0000ff", "#ffff00"],
            "rejected_colors": [
              {
                "color": "#00ff00",
                "reason": "Subject includes green accent glow."
              }
            ],
            "reason": "Magenta is absent from the subject and edge glow."
          },
          "storage": {
            "default_path": "assets/generated/home/home-hero-illustration.png",
            "raw_path": "assets/generated/home/raw/home-hero-illustration.png",
            "user_requested_path": "",
            "final_path": "assets/generated/home/home-hero-illustration.png",
            "copied_from_pixsembly": false
          },
          "reference_crop": "assets/refs/home/home-hero-illustration-crop.png",
          "prompt_file": "assets/asset-prompts/home/home-hero-illustration.md",
          "history": [
            {
              "round": 1,
              "action": "proposed",
              "note": "Initial AI analysis."
            },
            {
              "round": 2,
              "action": "confirmed",
              "note": "User confirmed asset 1."
            }
          ]
        }
      ]
    }
  ]
}
```

Paths inside `assets-plan.json` are relative to `.pixsembly/` unless explicitly stored as source-image paths or user-requested export paths.

## Background Strategy

Not every generated image should become transparent.

Assets that usually do not need transparency:

- full-bleed background images;
- texture blocks;
- rectangular product screenshots or panels;
- complex visuals intended to stay as rectangular image regions.

Assets that usually need transparency:

- logo marks;
- standalone illustrations;
- floating 3D elements;
- decorative objects;
- non-rectangular hero subjects that will be layered over HTML/CSS backgrounds.

For transparent assets, the background is selected as a key color that does not appear in the subject's main colors, accent colors, edge colors, glow, or semi-transparent regions.

Default key-color candidates:

- `#00ff00` green;
- `#ff00ff` magenta;
- `#000000` black;
- `#0000ff` blue;
- `#ffff00` yellow.

`#ffffff` is not a default candidate because white is common in UI images, highlights, glass effects, cards, and anti-aliased edges.

If no safe key color exists, the workflow must ask the user to choose one of these options:

- split the asset into smaller parts;
- generate a rectangular opaque image;
- use a model or provider path that can produce real transparency;
- accept higher post-processing risk.

## Prompt Generation

After review confirmation, the skill generates one prompt file per confirmed asset. Prompts are built from structured plan fields instead of freeform chat history.

Transparent key-color asset template:

```markdown
# <asset-id>

## Goal
Recreate only <asset description> from the reference crop as a standalone image asset.

## Reference
Use the provided crop as visual reference for shape, composition, proportions, material, lighting, and style.

## Subject
<structured description of the subject>

## Background
Place the subject on a perfectly flat solid <key-color> background for background removal.
The background must be one uniform <key-color> color with no shadows, gradients, texture, reflections, floor plane, or lighting variation.
Do not use <key-color> anywhere in the subject.

## Constraints
No surrounding dashboard UI.
No text labels unless the asset is explicitly a wordmark.
No border.
No mockup frame.
No watermark.
Leave generous padding around the subject.
Preserve the original asset's proportions and visual weight.
```

Opaque rectangular asset template:

```markdown
# <asset-id>

## Goal
Recreate the full rectangular visual asset from the reference crop.

## Reference
Use the provided crop as visual reference for color, texture density, lighting, and composition.

## Subject
<structured description of the subject>

## Background
Render as an opaque rectangular image. Do not use chroma key background. Do not add transparency.

## Constraints
Fill the entire canvas edge to edge.
No unrelated UI controls.
No watermark.
```

## Image Generation Execution

Generation is executed after the user confirms the review plan.

1. Read all `confirmed` assets that have not been generated.
2. Generate each asset's prompt file.
3. Crop source reference regions into `.pixsembly/assets/refs/<screen-id>/` when `source_bbox` is available.
4. Invoke `scripts/ask_draw.sh` with `--ref` when a reference crop exists.
5. Write raw output to `.pixsembly/assets/generated/<screen-id>/raw/<asset-id>.png` when transparency post-processing is needed.
6. For transparent assets, call `scripts/prepare_image_asset.py` with the selected key color and write the final image to `.pixsembly/assets/generated/<screen-id>/<asset-id>.png`.
7. For opaque assets, write the generated output directly as the final image.
8. Update `assets-plan.json` with model/provider metadata, command records, output paths, and status.
9. Generate or refresh `reports/assets-summary.md`.

Generation should be serial, not parallel, because image providers may be rate-limited and because multi-screen design consistency is easier to inspect asset by asset.

Per-asset statuses:

- `proposed`;
- `needs_review`;
- `rejected`;
- `confirmed`;
- `prompt_ready`;
- `generating`;
- `generated_raw`;
- `post_processed`;
- `generated`;
- `failed`.

Failures must not delete prompts, crops, raw outputs, or prior successful assets.

## Storage and Export

Default final assets remain under `.pixsembly/assets/generated/`.

If the user asks to place generated files in a specific project path, the skill records that path as `user_requested_path`. The default behavior is to generate under `.pixsembly/` first, then copy the final image to the requested path after confirmation.

If the requested target file already exists, the workflow must not overwrite it by default. It should ask for confirmation or choose a suffixed filename.

This storage concept refers only to file paths. It does not mean placing the element back into the original page layout during the assets stage.

## Summary Document

`reports/assets-summary.md` should be concise and useful to both the user and the reconstruction stage.

It should include:

- source mockup paths and canvas sizes;
- confirmed assets and their final paths;
- key-color or opaque background decisions;
- reference crop paths;
- prompt file paths;
- rejected candidates and rejection reasons;
- generation commands or command summaries;
- post-processing settings;
- notes for reconstruction.

Example:

```markdown
# Pixsembly Asset Summary

## Inputs
- Screen: home
- Source image: /absolute/path/to/home.png
- Canvas: 1440 x 1000

## Confirmed Assets

### 1. home-hero-illustration
- Category: complex_illustration
- Transparency: yes
- Key color: #ff00ff
- Reference crop: ../refs/home/home-hero-illustration-crop.png
- Prompt: ../asset-prompts/home/home-hero-illustration.md
- Generated asset: ../generated/home/home-hero-illustration.png
- Reason: Glass 3D illustration is costly to recreate with CSS.

## Rejected Candidates
- home-small-calendar-icon: rejected because it can be implemented with an icon library.

## Notes For Reconstruction
- Use HTML/CSS for cards, text, buttons, navigation, and common icons.
- Use the generated hero illustration as a standalone image asset.
- Use source bounding boxes only as initial reconstruction hints.
```

## Error Handling

Image read failure:
The stage reports that the path is unreadable, unsupported, or has unknown dimensions. It should not create a partial plan.

Uncertain AI analysis:
The candidate is marked `needs_review` and cannot be generated until the user confirms or edits it.

Invalid `source_bbox`:
Bounding boxes outside the canvas, extremely small boxes, or boxes that mostly cover normal UI are marked for review.

Key-color conflict:
The workflow records rejected key colors and asks the user to choose a safer color, split the asset, keep it opaque, or use a real transparency path.

Image generation failure:
The stage keeps the prompt, crop, and error record. The user can edit the prompt or background strategy and retry.

Post-processing failure:
The stage keeps the raw output and records the issue. The likely fixes are changing key color, increasing padding, regenerating the raw asset, or splitting the asset.

Storage conflict:
The stage does not overwrite existing user files unless the user explicitly approves it.

## Testing Strategy

Implementation should include focused tests for:

- `assets-plan.json` schema validation;
- review state transitions from `proposed` to `confirmed` or `rejected`;
- key-color selection, including the rule that `#ffffff` is not selected by default;
- source bounding box validation;
- path handling under `.pixsembly/`;
- user-requested export paths;
- idempotent reruns that do not overwrite confirmed plans or generated assets without explicit user intent;
- prompt file generation from structured plan fields;
- dry-run command generation for `scripts/ask_draw.sh` and `scripts/prepare_image_asset.py`.

## Handoff to Reconstruction

The reconstruction stage should only depend on:

- `.pixsembly/project.json`;
- `.pixsembly/assets/assets-plan.json`;
- `.pixsembly/assets/generated/<screen-id>/<asset-id>.png`;
- `.pixsembly/assets/reports/assets-summary.md`.

It may use `source_bbox` as an initial layout hint, but it must not assume generated assets are full-page canvases. Generated assets are standalone images containing only the split element itself.
