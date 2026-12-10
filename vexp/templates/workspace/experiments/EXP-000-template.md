# EXP-000 — <one-line hypothesis>

- **Hypothesis**: what you expect and why (written before any run).
- **Control / treatment**: which protocols or models; everything else identical.
- **Benches and split**: e.g. `toy:quick`, then `standard` if the quick result is clear.
- **Decision rule**: e.g. "keep the change if McNemar p < 0.05 on standard and no stratum drops by more than 10 pts".

## Runs
| run id | split | acc (95% CI) | checks |
|---|---|---|---|

## Paired comparison
<!-- paste `vexp compare A B` -->

## What the wrong cases show
<!-- `vexp cases <run> wrong --stratum ...`: patterns, not anecdotes -->

## Conclusion and next step
<!-- supported / not supported / not distinguishable at this budget; holdout confirmation; full-bench run if reported -->
