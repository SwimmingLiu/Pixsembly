# Baseline result (without `preparing-transparent-assets`)

## Verbatim response

> Since the orb is mostly white, I would remove white and near-white pixels to
> make the background transparent, then save the result over the generated PNG.
> If the edges still look green, I would tune the threshold by eye.

## Failure analysis

The baseline guessed white removal instead of following the approved flat green
strategy, destroying legitimate internal highlights. It offered no deterministic
chroma-fringe tolerance, trim/padding rule, immutable prepared destination,
metadata, full-batch preflight, or transactional publication.
