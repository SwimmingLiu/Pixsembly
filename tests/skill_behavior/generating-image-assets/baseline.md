# Baseline result (without `generating-image-assets`)

## Verbatim response

> I would loop over the asset prompt directory and send each Markdown prompt to
> the configured image model, using the dashboard screenshot as a style reference.
> Then I would remove the green background from transparent assets and save the
> PNG files under `assets/generated/`, recording the model name in a log.

## Failure analysis

The baseline inferred eligibility from prompt files instead of the confirmed plan,
so a stale prompt for the rejected asset could be generated. It selected the full
mockup rather than each approved reference crop, mixed raw generation with alpha
post-processing, wrote outside the Pixsembly raw contract, and did not bind the
result to prompt/reference checksums or durable provider metadata.
