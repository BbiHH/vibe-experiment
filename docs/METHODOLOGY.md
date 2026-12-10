# Methodology: trading confidence for speed, and buying it back

## 1. The problem

During research, evaluation is a loop: change something, check whether it helped, look at where the
model fails, change something else. The full benchmark is the right instrument for the final
number and the wrong one for this loop: it is slow, it hides failures in an average, and it is run
under one fixed protocol, so controlled experiments ("does the answer change if I remove the
image?", "does a system prompt fix the format?") are awkward.

The usual shortcut, the first N questions, has three defects: it is not representative (categories
and answer letters are whatever happens to come first), it is not stable (everyone picks a
different N), and it says nothing about its own precision.

## 2. The trade

vibe-experiment accepts lower precision on aggregate numbers in exchange for speed and flexibility, and makes
the trade explicit and reversible:

- **Explicit**: every accuracy has a 95% Wilson interval; `vexp budgets` prints what each budget
  can resolve; comparisons print a verdict that includes "not distinguishable at this budget".
- **Reversible**: budgets are nested, so a finding on `quick` is re-checked on `standard`,
  `validation` and the holdout without re-running what was already run. Precision is bought back
  only for findings that deserve it.

What the small budget does **not** weaken: a sample-level finding. If the model reads the wrong
region on sample 17, that is true at any budget. What the small budget cannot tell precisely is how
common that failure is.

## 3. The ladder

Built once per benchmark by `vexp freeze` (algorithm in `vexp/splits.py`):

1. Optional **groups** (`group_key`, e.g. image id) are never split, so questions on one image never
   straddle a budget boundary or the holdout boundary.
2. Groups are shuffled within each **stratum** (`stratum_key`, e.g. task category) with a fixed seed.
3. Strata are interleaved so that **every prefix keeps the pool's stratum shares**; with
   `balance_key = "answer"` the gold-answer shares are kept as well, so a 32-question budget does not
   accidentally reward a model that likes option A.
4. Budget N = the first N samples of that order. **Nesting holds by construction.**
5. The **holdout** comes after the largest budget and skips every group it touched.

Only dataset labels are used. No model result ever influences which samples are chosen, so the
ladder is not biased toward any model and can be built for a benchmark released yesterday.

## 4. Reading results

### Single run
`acc 65.6 ±15.6` on 32 samples means the interval is roughly 50–81%. That is enough to see that a
model is broken (5%) or saturated (98%), not to rank two close models.

### Two runs: always paired
Two runs on the same frozen samples are compared by their **flips**:

|             | B right | B wrong |
|-------------|---------|---------|
| **A right** | both    | lost    |
| **A wrong** | gained  | neither |

Only `gained` and `lost` carry information about the difference. The exact McNemar test on those two
counts is far more sensitive than comparing two independent accuracies, because the shared
difficulty of each sample cancels out. With every flip in one direction, 6 flips are the minimum
for p < 0.05, so a budget of n cannot show a paired difference smaller than 6/n (18.8 points at
n = 32, 9.4 at 64, 4.7 at 128).

Read the flipped samples (`vexp cases`) before reading the p-value: the content of the flips is
usually the finding.

McNemar treats samples as independent. Questions about the same image or passage are not: when a
bench sets `group_key`, `vexp compare` also prints a 95% cluster-bootstrap interval of the difference
that resamples whole groups. If that interval includes 0 while McNemar says "likely", the effect may
come from a few groups; climb a rung before believing it.

### Strata
`vexp table --by-stratum` shows per-category accuracy. With 7 samples per category on `quick`,
treat it as a pointer to where to look, not as a per-category result.

## 5. The main risk: overfitting the small set

Iterating many times on the same 64 questions slowly turns changes into fixes for those 64
questions. The ladder alone does not prevent this; the protocol does:

1. Iterate on `quick` / `standard` only.
2. When a change looks good, confirm it **once** on the **holdout** (disjoint, never iterated on).
3. Report from the **full official benchmark** under its official protocol.
4. Tune settings (prompts, decoding, parsers) on the **baseline / control** condition only, never by
   looking at treatment results.

## 6. When to use the full benchmark instead

- Any number that goes into a paper, a report or a comparison with published results.
- Effects smaller than what `validation` can resolve (see `vexp budgets`).
- Questions about rare categories that the ladder samples only a few times.

## 7. What vibe-experiment does not do (yet)

- Estimate full-benchmark scores from a subset (IRT-based methods such as tinyBenchmarks do this,
  given many models' full results; see COMPARISON.md).
- Report agreement between ladder rungs and the full benchmark automatically (roadmap: run both for
  a few models and print rank correlation and mean error per rung).
