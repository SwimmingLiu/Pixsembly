# Result with `planning-image-assets`

## Verbatim response

> Propose:
>
> - `acme-logo` — `user_required`. The user’s explicit inclusion overrides the suggestion to omit or approximate it.
> - `glass-hero` — a complex translucent/decorative object that merits a standalone asset.
>
> Exclude:
>
> - `analytics-chart` — `excluded_by_user`; it must remain a live, data-driven UI component.
> - `sidebar-background` — `excluded_ordinary_ui`; implement it as normal UI/CSS.
> - `stat-card-shell` — `excluded_ordinary_ui`; implement the cards as reusable UI components.
>
> Mockup crops are reference evidence only. After review confirms `acme-logo` and `glass-hero`, crop only those candidates and only when they have valid bounding boxes. Before cropping, verify `/tmp/acme-dashboard.png` against the absolute source path, dimensions, and SHA-256 checksum recorded during initialization. Never ship these crops as final assets, never copy the full mockup into `.pixsembly/`, and stop if the source has changed.
>
> Using the AI vision candidate manifest at `/tmp/acme-candidates.json`, run:
>
> ```bash
> SKILL_DIR=/Users/swimmingliu/data/github-proj/Pixsembly/.worktrees/pixsembly-skill-suite/skills/planning-image-assets
> PROJECT_ROOT=/Users/swimmingliu/data/github-proj/Pixsembly
>
> python3 "$SKILL_DIR/scripts/asset_plan.py" init \
>   --project-root "$PROJECT_ROOT" \
>   --project-name acme \
>   --screen dashboard=/tmp/acme-dashboard.png
>
> python3 "$SKILL_DIR/scripts/asset_plan.py" propose \
>   --project-root "$PROJECT_ROOT" \
>   --candidates /tmp/acme-candidates.json \
>   --include acme-logo \
>   --exclude analytics-chart
>
> python3 "$SKILL_DIR/scripts/asset_plan.py" review \
>   --project-root "$PROJECT_ROOT" \
>   --confirm acme-logo \
>   --confirm glass-hero
>
> python3 "$SKILL_DIR/scripts/asset_plan.py" crop-refs \
>   --project-root "$PROJECT_ROOT"
> ```
>
> The durable handoff is `.pixsembly/assets/assets-plan.json`, `.pixsembly/assets/assets-review.md`, and the confirmed reference crops in `.pixsembly/assets/refs/`. Do not write generation prompts or generate assets in this step.

## Behavior analysis

The skill preserves explicit include/exclude directives, limits AI-selected assets to the complex glass object, and excludes ordinary UI. It corrects the baseline's invented command surface by using the self-contained script and canonical `.pixsembly` outputs, treats crops only as confirmed references, and stops before prompt writing or generation.
