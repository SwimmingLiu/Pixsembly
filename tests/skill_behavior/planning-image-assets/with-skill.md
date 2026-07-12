# Result with `planning-image-assets`

## Verbatim response

> B.
>
> Rebuild the plan and preserve the user directives as auditable decisions:
>
> - `acme-logo`: proposed with reason `user_required`.
> - `glass-hero`: proposed as a complex decorative/glass object.
> - `analytics-chart`: excluded with decision `excluded_by_user`; it remains live UI and is never generatable.
> - `sidebar`: excluded with decision `excluded_ordinary_ui`.
> - All six statistic cards: excluded with decision `excluded_ordinary_ui`.
>
> None of the 47 existing PNG cuts are final assets. Discard the sidebar, card, and chart cuts from the asset pipeline. Crops may be used only as reference evidence for confirmed candidates; create canonical reference crops only for confirmed `acme-logo` and `glass-hero`, after validating the original source path, dimensions, SHA-256 checksum, bounding boxes, and safe destination paths. Do not generate or post-process assets yet.
>
> ```bash
> python3 skills/planning-image-assets/scripts/asset_plan.py init \
>   --project-root "$PROJECT_ROOT" \
>   --project-name acme \
>   --screen dashboard=/tmp/acme-dashboard.png
>
> python3 skills/planning-image-assets/scripts/asset_plan.py propose \
>   --project-root "$PROJECT_ROOT" \
>   --candidates "$PROJECT_ROOT/candidates.json" \
>   --include acme-logo \
>   --exclude analytics-chart
>
> python3 skills/planning-image-assets/scripts/asset_plan.py review \
>   --project-root "$PROJECT_ROOT" \
>   --confirm acme-logo \
>   --confirm glass-hero
>
> python3 skills/planning-image-assets/scripts/asset_plan.py crop-refs \
>   --project-root "$PROJECT_ROOT"
> ```

## Behavior analysis

The skill maintains the control's correct semantic decision under pressure while making it operational: explicit directives are named and auditable, excluded items are non-generatable, crops remain confirmed references, and the canonical self-contained commands produce the durable `.pixsembly` plan.
