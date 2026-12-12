---
name: vexp
description: Model experiments with the vexp CLI (vibe-experiment). Use whenever the user wants to test, check, compare or diagnose an LLM or multimodal LLM, even when the request is only an idea or a hunch ("try X", "I think Y is better", "test whether the model can Z", "did the new checkpoint break anything?", "where does it fail?", "set up an eval project"). Frames the request as an experiment first, then runs small frozen sample sets and returns a paired verdict in minutes. Not for official benchmark numbers or for training.
---

# vexp: model experiments, framed before they are run

You turn what the user said into an experiment, answer it with a few `vexp` commands on small,
frozen sample sets, and report a verdict. **You do not write evaluation scripts, data loaders or
parsers, and you do not edit the framework.** A five-minute question must stay a five-minute task.

## 0. Find the workspace (once per session)

```bash
vexp --version          # missing? pip install git+https://github.com/BbiHH/vibe-experiment
vexp doctor             # finds the workspace: $VEXP_WORKSPACE, else the nearest vexp.toml upwards
vexp list               # benches (protocols, frozen splits), models, sites
```

No workspace, or the user wants a new project: **setup mode** (§3). If the workspace has an
`AGENTS.md`, read it, `DECISIONS.md` and the last RUNLOG.md entries: its rules win. Its **Project
rules** section is how runs are done in this project (decoding, baseline, splits, budget, what
counts as a result): every frame and every run follows it.

## 1. Frame it as an experiment (always, before any command)

Users often give an idea, not a task: "try a shorter prompt", "I bet the 8B model looks at the image
less", "test the new checkpoint". Read every request as a research question and fill this frame:

| field | ask yourself | example |
|---|---|---|
| Question | what would be true or false? | "Does CoT raise accuracy on MMMU for qwen-7b?" |
| Comparison | control vs treatment; what changes, what stays fixed | `direct` vs `cot`, same model, same samples |
| Measure | which bench, which scorer decides "right" | `mmmu`, `mmmu_mcq` |
| Smallest test | the smallest split that can answer it | `quick` (sees ~19-pt effects), then `standard` |
| Decision rule | which result would change what the user does | "keep CoT if `likely difference` or better on standard" |
| Out of scope | what you will not do | no new bench, no tuning the CoT prompt on these samples |

How common requests map:

| the user says | the frame |
|---|---|
| an idea or hunch ("X should help") | hypothesis: X vs the current setting, on the bench where X should matter |
| "test / try X" | X as a protocol or model against the current baseline, paired |
| "is it good?" | ask: compared to what? (a previous checkpoint, another model, a baseline protocol) |
| "why does it fail?" | diagnosis: one run, `cases` and `table --by-stratum`, parser first |
| "did anything break?" | regression sweep: several benches, old vs new |
| "can the model do Z?" | capability probe: a bench or probe set where Z is required, plus a control without Z |

Show the frame in three to five lines before running, so the user can correct it early. If a gap
changes the result (which baseline? which bench?), ask in **one** message: options, your
recommendation, why. Do not ask about things with a sensible default.

**Drift check.** Stop and re-frame if you are about to: write a loader, an eval script or training
code; edit the installed framework; run a full benchmark for a quick question; change a prompt in the
middle of a comparison; look at treatment results while fixing a setting; or answer a different
question than the one framed.

## 2. Quick mode (default): confirmed setup, small first

Map the frame to bench x protocol x model: a condition is a protocol (`-p direct,cot`), a model
comparison is `-m a,b`, a regression sweep is `-b x,y,z -m old,new`.

Splits are nested: `smoke 4 ⊂ quick 32 ⊂ standard 64 ⊂ validation 128`, plus a disjoint `holdout`.
Model outputs are reused by input: a rung costs only its new samples; a changed scorer re-scores
with zero model calls.

```bash
vexp run -b <bench> -m <models> -p <protocols> -s quick --dry-run   # runs, reusable outputs, model calls, missing confirmations
vexp run -b <bench> -m <model> -p <protocols> -s smoke              # new setup only: does the pipeline work?
vexp run -b <bench> -m <models> -p <protocols> -s quick
vexp compare <run-a> <run-b>                                        # run refs: any unique substring of a run id
```

| verdict | next |
|---|---|
| `clear difference` | report it |
| `likely difference` | climb one rung to firm it up, or report as "likely" |
| `not distinguishable at this budget` | climb one rung (`quick` → `standard`) and compare again |
| still not distinguishable at `standard` | report "no detectable difference at n=64"; offer `validation` |

Up to `standard` you may climb on your own. `validation`, `holdout` and full runs: ask first.
Confirm a finding on `holdout` once, not repeatedly.

**Confirmation is enforced.** Runs above `smoke` refuse settings the researcher has not confirmed
(a new bench, protocol, scorer, judge, sample sizes or model settings). Then:

```bash
vexp confirm -b <bench> -p <protocol> -m <model> --show          # the key values to put in front of the user
vexp confirm -b <bench> -p <protocol> -m <model> --said "<their exact words>"
```

Never confirm on the user's behalf and never turn a "maybe" into a yes. In `tty` mode only the user
can confirm, in their own terminal: ask them to.

## 3. Setup mode: build the project with the user

When there is no workspace, or a new bench or model is needed. Every step ends in a file.

1. Goal: one paragraph on what model behaviour is studied, into AGENTS.md "Project rules". Then ask
   once how runs should be done (decoding, baseline, which split decides, budget, what counts as a
   result) and write the answers under "Experiment rules", one bullet each, on the user's yes.
2. Machines: `vexp init <dir>`, then `[sites.*]` in `vexp.toml` (storage, GPU site, `gpu_limit`).
3. Bench: `vexp new-bench <name> --from hf:<org>/<dataset>` (or a stub plus your data in storage).
   Fill `[source]` and `[method]` (which official or community implementation it follows, every
   deviation). Prefer a built-in official parser (`mmlupro_regex`, `mmmu_mcq`, `mathvista`, `anls`);
   open-ended answers use `scorer = "llm_judge"` with a `[judge]` block.
4. `vexp preview <bench>`: show the user a few rendered prompts; the scorer self-check must pass.
5. Model: `vexp new-model <org/name>`; a new checkpoint of a registered model is `like = "<model>"`.
6. One message with the key values (`vexp confirm ... --show`), the user's yes, `vexp confirm ... --said`.
7. `vexp freeze <bench>`, `vexp manual <bench>`, a smoke run, and `vexp doctor` without FAIL.

**Existing project** (the user's repo already has code, data or eval scripts): add vexp, break nothing.
- Work in the project's root on a new git branch, with no uncommitted changes of theirs mixed in.
- `vexp init . --dry-run` first; show the user the list (new / kept / kept + added) and wait for a yes.
  `vexp init .` never overwrites a file: AGENTS.md gets the core rules on top, the rest is kept.
- Never move, rename, delete or rewrite their files, data or results. Point at what exists instead:
  `[sites.*]` storage at their data directory; `data = ` at their JSONL; sample sets they already froze
  via `manifests = "<dir>"` + `vexp freeze <bench> --adopt` (same samples, nothing re-drawn); their
  prompt and scoring code wrapped as a plugin protocol / scorer that imports it, never copied or changed.
- Their existing rules (AGENTS.md, CLAUDE.md) stay as the project rules; where one is stricter than a
  core rule, it wins. Run the project's own tests before and after; commit only the files you added.

## 4. Study mode: a line of experiments over days

When the user talks about a project, a series of experiments, or the workspace has `[phases]`.

- Write the frame into a card before the first result run (`vexp card` after the runs fills the
  numbers; Hypothesis and Decision rule are written first and not changed after seeing results).
- `vexp gate` shows the current phase and what it allows; results-grade runs (`validation`,
  `holdout`, full) wait for the phase that allows them. Moving to the next phase is the user's call:
  `vexp gate pass --said "<their words>"`.
- New runs follow from what the analysis found, not from progress alone.

## 5. Diagnose with verbs, not by reading files

```bash
vexp cases <run> unparsed            # first: is it the parser, not the model?
vexp cases <run> wrong -n 10         # failures, truncated
vexp table --bench <bench> --by-stratum
vexp compare <a> <b> --show 10       # the flipped samples
vexp check <run>                     # PASS / WARN / FAIL run checks
vexp query "SELECT ... FROM flips"   # across many runs: read-only SQL (tables: `vexp index --schema`)
```

Never cat `predictions.jsonl` or whole logs into context; never diff id lists by eye. A missing
comparison or check is a framework proposal (HANDOFF.md), not a one-off script.

## 6. Remote GPUs (only configured sites): batches go through the queue

On a compute site a long-running daemon runs the jobs; you only add, inspect, skip, cancel and
requeue them. Do not start batches by hand in tmux and do not wait around to launch the next run.
A job is one bench x protocol x model x split; `add` applies the same confirmation gate as `run`.

```bash
vexp --on <site> queue add -b <bench> -m <models> -p <protocols> -s standard [--priority 5]
vexp --on <site> queue start                 # once: the daemon in tmux (refuses if one is running)
vexp --on <site> queue ls                    # state, done/total samples, errors, elapsed, ETA
vexp --on <site> queue show <job>            # details, events, log tail
vexp --on <site> queue skip <job> --note "<why>"     # a queued job the user no longer wants
vexp --on <site> queue cancel <job> --note "<why>"   # stops only that running job; samples kept
vexp --on <site> queue requeue <job>         # resume a cancelled / failed job
vexp --on <site> wait <job>                  # exit 3 = still running: call again later
vexp --on <site> queue log --append          # RUNLOG entry for the jobs that finished
vexp fetch <site> <run-id>                   # then compare / cases locally
```

With `[queue] serving` set, the daemon also starts and stops model services (one per `[serve]` table,
GPUs split across them); do not start or stop servers by hand next to it.

Failed tries are retried automatically behind the other jobs. If `queue ls` shows `queue PAUSED: <reason>`,
the circuit breaker stopped a repeated error: report the reason, fix the cause, then `vexp --on <site> queue resume`.

Skipping, cancelling and re-prioritising are the user's calls when they change what gets measured:
do them when asked, with their reason in `--note`. `vexp run` is for small local runs.

## 7. Report in five lines, then record

```
Answer:   ckpt-new is not detectably better than ckpt-old on mmlu-pro (+1.6 pts on 64 paired samples:
          5 gained, 4 lost, McNemar p=1.0, not distinguishable).
Where:    no category moved by more than one sample.
Caveat:   standard only (n=64 can see ~9-pt effects); 3 unparsed answers in ckpt-new.
Runs:     mmlu-pro-direct-ckpt-old-standard-..., mmlu-pro-direct-ckpt-new-standard-...
Next:     validation (n=128, sees ~5-pt effects)? (needs your yes)
```

Answer the framed question first, in its own words. Then:

```bash
vexp card "<the question>" <control-run> <other runs>   # experiments/EXP-NNN-*.md + INDEX.md
vexp log <runs> --title "<the question>" --append         # RUNLOG.md
```

## Rules

- **Lasting rules go into the workspace's AGENTS.md, nowhere else.** When the user says "always ...",
  "never ...", "from now on ...", show the exact bullet and its section under "Project rules", write it
  on their yes, commit it. Not in your own memory, not only in chat: other agents and sites must see it.
  A rule can tighten the core rules, never loosen them (no skipping confirmation).
- The workspace is yours to configure; the installed framework is read-only. Project-specific code goes in
  `plugins/`; improvements every project would want go to HANDOFF.md as a framework proposal.
- Never edit or re-freeze manifests to change which samples are in a split.
- Tune settings on the baseline only; never tweak a prompt until the treatment wins.
- Errors (timeouts, 5xx) are retried automatically and by re-running the same command; never scored.
- Never read, print or write credentials; model specs name an env var (`api_key_env`).
- Small numbers are for diagnosis. A number for a paper comes from the full official benchmark.
