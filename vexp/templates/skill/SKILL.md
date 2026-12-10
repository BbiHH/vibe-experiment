---
name: vexp
description: Quick model experiments with the vexp CLI (vibe-experiment). Use when the user wants to quickly test, check, compare or diagnose an LLM or multimodal LLM, e.g. "does this prompt / CoT / checkpoint / model help?", "did the new checkpoint break anything?", "where does the model fail?", "is the parser or the model wrong?". Runs small frozen sample sets and returns a paired verdict in minutes. Not for official benchmark numbers or for training.
---

# vexp: quick model experiments

You answer a model question with a few `vexp` commands on small, frozen, stratified sample sets,
and report a verdict. **You do not write evaluation scripts, data loaders or parsers.** That is the
whole point: a five-minute question must stay a five-minute task.

## 0. Find the workspace (once per session)

```bash
vexp --version          # missing? pip install git+https://github.com/<owner>/vibe-experiment
vexp doctor             # finds the workspace: $VEXP_WORKSPACE, else the nearest vexp.toml upwards
vexp list               # benches (protocols, frozen splits), models, sites
```

- No workspace: ask the user where it is (then use `export VEXP_WORKSPACE=/abs/path`), or offer
  `vexp init <dir>`; `vexp init demo --example` is a 60-second toy with mock models.
- If the workspace has an `AGENTS.md`, read it and its last RUNLOG.md entries: its rules win.

## 1. Map the question to bench x protocol x model

| The user asks | Run |
|---|---|
| does a prompt / CoT / system prompt / other condition help | one model, two protocols: `-p direct,cot` |
| model A vs model B, old vs new checkpoint | one protocol, two models: `-m a,b` |
| did anything break | several benches, both checkpoints: `-b x,y,z -m old,new` |
| where does it fail | one run, then `cases` and `table --by-stratum` |

Missing a bench? `vexp new-bench <name> --from hf:<org>/<dataset>` imports a Hugging Face split
(rows and images into storage, a pre-filled spec with guessed keys); otherwise `vexp new-bench <name>`
writes a stub. Use the benchmark's official parser if it is built in (`mmlupro_regex`, `mmmu_mcq`,
`mathvista`, `anls`); open-ended answers: `scorer = "llm_judge"` with a `[judge]` block. Missing a model?
`vexp new-model <org/name>`; a new checkpoint of a registered model: `like = "<model>"` plus its `model`. Then `vexp freeze <bench>`. **New benches, protocols, model settings and scorers change
results: state the key values and get the user's yes before running them.** Existing ones need no
permission.

## 2. Climb the ladder, smallest first

Splits are nested: `smoke 4 ⊂ quick 32 ⊂ standard 64 ⊂ validation 128`, plus a disjoint `holdout`.
Model outputs are reused by input: a rung costs only its new samples, and after changing a parser,
scorer or answer key, just re-run: zero model calls.

```bash
vexp run -b <bench> -m <model> -p <protocols> -s smoke    # new setup only: does the pipeline work?
vexp run -b <bench> -m <model> -p <protocols> -s quick
vexp compare <run-a> <run-b>                               # run refs: any unique substring of a run id
```

Act on the verdict, not on the two accuracies:

| verdict | next |
|---|---|
| `clear difference` | report it |
| `likely difference` | climb one rung to firm it up, or report as "likely" |
| `not distinguishable at this budget` | climb one rung (`quick` → `standard`) and compare again |
| still not distinguishable at `standard` | report "no detectable difference at n=64"; offer `validation` |

Up to `standard` you may climb on your own. `validation`, `holdout` and full runs: ask first.
Confirm a finding on `holdout` once, not repeatedly.

## 3. Diagnose with verbs, not by reading files

```bash
vexp cases <run> unparsed            # first: is it the parser, not the model?
vexp cases <run> wrong -n 10         # failures, truncated
vexp table --bench <bench> --by-stratum
vexp compare <a> <b> --show 10       # the flipped samples
vexp check <run>                     # PASS / WARN / FAIL run checks
```

Never cat `predictions.jsonl` or whole logs into context; never diff id lists by eye. If a needed
comparison is missing, say so; don't write a one-off script.

## 4. Remote GPUs (only configured sites)

```bash
vexp --on <site> --detach run -b <bench> -m <model> -s standard   # tmux on the site, prints the session
vexp --on <site> wait <session>                                   # exit 3 = still running: call again
vexp fetch <site> <run-id>                                        # then compare / cases locally
```

## 5. Report in five lines, then log

```
Answer:   ckpt-new is not detectably better than ckpt-old on mmlu-pro (+1.6 pts on 64 paired samples:
          5 gained, 4 lost, McNemar p=1.0, not distinguishable).
Where:    no category moved by more than one sample.
Caveat:   standard only (n=64 can see ~9-pt effects); 3 unparsed answers in ckpt-new.
Runs:     mmlu-pro-direct-ckpt-old-standard-..., mmlu-pro-direct-ckpt-new-standard-...
Next:     validation (n=128, sees ~5-pt effects)? (needs your yes)
```

Then record it, so the next session starts here:

```bash
vexp card "<the question>" <control-run> <other runs>   # experiments/EXP-NNN-*.md + INDEX.md
vexp log <runs> --title "<the question>" --append         # RUNLOG.md
```

Fill in the card's Hypothesis and Conclusion; never copy numbers by hand.

## Rules

- Never edit or re-freeze manifests to change which samples are in a split.
- Tune settings on the baseline only; never tweak a prompt until the treatment wins.
- Errors (timeouts, 5xx) are retried by re-running the same command; they are never scored.
- Never read, print or write credentials; model specs name an env var (`api_key_env`).
- Small numbers are for diagnosis. Say so if the user wants a number for a paper: that comes from
  the full official benchmark.
