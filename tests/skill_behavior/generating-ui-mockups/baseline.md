# Baseline result (without `generating-ui-mockups`)

## Verbatim response

> Execution order:
>
> 1. Read `dashboard.md` and `settings.md`.
> 2. Extract one shared style contract covering the sidebar, typography, colors, spacing, and components.
> 3. Generate `dashboard.png` first with the dashboard prompt plus that contract.
> 4. Generate `settings.png` using the same contract and `dashboard.png` as a visual reference.
> 5. Save both images and reproducibility manifests containing the original prompt, shared contract, provider/model, seed, dimensions, reference image, and generation parameters.
>
> ```bash
> mkdir -p mockups/{outputs,manifests}
> image-provider generate \
>   --prompt-file dashboard.md \
>   --style-file /tmp/shared-style.md \
>   --seed 42001 --size 1440x1024 \
>   --output mockups/outputs/dashboard.png \
>   --metadata mockups/manifests/dashboard.json
>
> image-provider generate \
>   --prompt-file settings.md \
>   --style-file /tmp/shared-style.md \
>   --reference mockups/outputs/dashboard.png \
>   --seed 42002 --size 1440x1024 \
>   --output mockups/outputs/settings.png \
>   --metadata mockups/manifests/settings.json
> ```
>
> The second generation starts immediately after the dashboard exists so it can inherit its visual language reliably.

## Failure analysis

The baseline serialized generation and carried the first screen forward, but its reproduction contract was not durable. It placed the shared style input under `/tmp`, wrote outputs outside `.pixsembly/design/mockups/<screen-id>/<revision>.png`, and proposed provider metadata without a persisted Pixsembly manifest output record. A later workflow stage could not reliably resume from those artifacts.
