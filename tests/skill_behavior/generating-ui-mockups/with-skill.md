# Result with `generating-ui-mockups`

## Verbatim response

> I’ll verify both approved prompts, then generate the screens serially—dashboard first, settings second—so the dashboard output becomes a reference for settings:
>
> ```bash
> test -f .pixsembly/design/prompts/dashboard.md &&
> test -f .pixsembly/design/prompts/settings.md &&
> skills/generating-ui-mockups/scripts/ask_draw.sh generate-set \
>   --project-root "$PWD" \
>   --screen dashboard \
>   --screen settings \
>   --revision 1 \
>   --model gpt-image-2
> ```
>
> I’ll then inspect:
>
> - `.pixsembly/design/mockups/dashboard/1.png` and `1.png.json`
> - `.pixsembly/design/mockups/settings/1.png` and `1.png.json`
> - `.pixsembly/design/manifest.json`
>
> The adjacent JSON files preserve provider, model, prompt, parameters, and references for reproduction; the manifest is the durable handoff. I will not parallelize generation because settings must inherit the dashboard’s exact visual system.

## Behavior analysis

The skill corrected the durable-handoff failure. The response uses the canonical self-contained command, explicitly serializes dashboard before settings, carries the first output forward for continuity, and identifies the revisioned images, adjacent provider metadata, and stage manifest under `.pixsembly/`.
