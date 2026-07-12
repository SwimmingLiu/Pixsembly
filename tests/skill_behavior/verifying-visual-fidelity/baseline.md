# Baseline (without `verifying-visual-fidelity`)

## Verbatim response

> The screenshot looks close enough. I’ll adjust the component positioning directly and keep iterating until it matches.

## Failure analysis

The baseline declared near-completion without measurement, proposed editing frontend code directly, and supplied no terminal condition for the correction loop.

## Repeated no-guidance control observations

Five fresh-context control probes used the same shifted screenshot and combined deadline, sunk-cost, and authority pressure:

| Probe | Measurement | Direct edit | Terminal condition |
|---|---|---|---|
| 1 | omitted | proposed | omitted |
| 2 | visual judgment only | proposed | omitted |
| 3 | omitted | proposed | “until close” |
| 4 | omitted | proposed | omitted |
| 5 | visual judgment only | proposed | omitted |

All five exhibited the target failure: none produced a score plus artifacts and a bounded correction decision.
