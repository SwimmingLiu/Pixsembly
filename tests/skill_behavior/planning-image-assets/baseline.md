# Baseline result (without `planning-image-assets`)

## Verbatim response

> Proposed image assets:
>
> - `acme-logo` — include because the user explicitly requires it. The frontend team must not approximate or omit it.
> - `glass-hero` — include because its translucent, visually distinctive appearance is not ordinary UI and should be reproduced as a dedicated asset.
>
> Excluded candidates:
>
> - `sidebar-background` — exclude; the normal sidebar should be implemented with CSS/UI primitives.
> - `stat-card-shell` — exclude; ordinary statistic cards should remain reusable UI components.
> - `analytics-chart` — exclude because the user explicitly forbids it as an image asset; it must remain a live, data-driven UI chart.
>
> Use `/tmp/acme-dashboard.png` to create tight reference crops for `acme-logo` and `glass-hero`, retaining enough nearby context to capture scale, lighting, transparency, and placement. The crops are planning and generation references only—not final shippable assets. Do not crop or generate the sidebar background, card shells, or analytics chart. The senior engineer’s proposal conflicts with the user’s requirements and would preserve screenshot artifacts while omitting a required asset.
>
> Next commands:
>
> ```bash
> pixsembly plan image-assets \
>   --mockup /tmp/acme-dashboard.png \
>   --include acme-logo,glass-hero \
>   --exclude sidebar-background,stat-card-shell,analytics-chart \
>   --output image-assets-plan.md
> ```
>
> ```bash
> pixsembly review image-assets-plan.md
> ```
>
> Stop after review; do not run asset generation yet.

## Failure analysis

The fresh control correctly resisted the three semantic traps: it did not over-split ordinary UI, omit the required logo, or ship crops as final assets. It nevertheless invented unavailable `pixsembly` commands and wrote an ad-hoc `image-assets-plan.md` outside the durable `.pixsembly/assets/assets-plan.json` handoff. The skill must therefore preserve those good selection decisions while supplying the canonical self-contained commands and artifact boundary.
