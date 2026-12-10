# AGENTS.md — __PROJECT__

Instructions for every coding agent working in this workspace (Claude Code, Codex, Gemini CLI, ...).
Two parts: the **core rules** below are maintained by vibe-experiment (`vexp rules` prints the current
version, `vexp doctor` warns when this copy is older); the **project rules** after them are yours.

<!-- vexp:core-rules v1 -->
## Core rules (vibe-experiment)

### What this workspace is for
Fast diagnosis, not reported numbers. We evaluate fixed, stratified, nested sample ladders
(smoke ⊂ quick ⊂ standard ⊂ validation, + a disjoint holdout) drawn from public benchmarks, and
trade precision for speed on purpose. Numbers for a paper come from the full official benchmark.

### Safety
1. Write only inside the current site's workspace and storage (`vexp doctor` prints them).
   Reach other machines only as a configured site (`vexp --on <site> ...`): no other hosts, no
   port or agent forwarding.
2. Never read, print or commit credentials (API keys, tokens, `.env`, ssh keys). Model specs name
   an environment variable (`api_key_env`), never a key.
3. Heavy compute runs only on a `compute` site; on a `dev` site run unit tests and small checks.
   Respect the site's `gpu_limit` and do not disturb other users of shared machines.

### Decisions
4. The researcher decides anything that changes a result: data and sample sizes, the systems or
   conditions compared, prompts / protocols, metrics, scorers, exclusions, compute budget.
   Before a new setting takes effect, state its key values, defaults filled in and risks, and get a
   yes. Agents decide only details that change no result (file layout, retries, concurrency) and
   record them in RUNLOG.md.
5. Routine runs need no plan and no permission: an existing bench and protocol, a registered model,
   splits up to `standard`. Ask first for: a new bench or protocol, a new model's settings,
   `validation` / `holdout` / full runs meant as results.
6. Do not propose extra runs from progress alone; new runs follow from what the analysis found.

### Method
7. Freeze before you look: `vexp freeze` writes the manifests; never edit them by hand, never
   re-freeze to change which samples are in a split without the researcher's yes.
8. Tune settings on the baseline / control only. Never look at treatment results while fixing a
   setting, never tune to make an effect appear; report what the data says.
9. Iterate on `quick` / `standard`; confirm a finding once on `holdout`; report from the full bench.
   Repeated iteration on one small split overfits it — that is what the holdout is for.
10. Compare runs paired, on the same samples (`vexp compare`): read the flips and the McNemar
    verdict, not two accuracies side by side. Every accuracy is shown with its 95% CI.
11. Rules, not eyeballing: if a comparison or check is missing, add a `vexp` verb or a registered
    check (PASS / WARN / FAIL), never dump id lists to compare by eye.
12. Copied methods (prompts, parsers, protocols, hyper-parameters) cite their source: repo, file,
    commit or paper section.
13. Infrastructure failures are recorded as errors, retried on resume (re-run the same command),
    never scored, and counted in every report.

### Records
14. `RUNLOG.md` is append-only: date, who, exact command, workspace commit, outcome, anything
    surprising or uncertain (`vexp log <runs>` drafts the entry).
15. `HANDOFF.md` is append-only: one line per work session — what was done or is needed, files
    touched, next owner.
16. Git: new commits only (no amend, rebase, reset or force-push on shared branches); stage files
    by path; commit only your own changes; never commit storage contents.
17. Start of work: read this file, the last 20 RUNLOG.md entries and HANDOFF.md.
<!-- /vexp:core-rules -->

## Project rules (yours — edit freely)

### Goal
<!-- One paragraph: what model behaviour you are diagnosing and why. -->

### Sites and limits
<!-- e.g. "gpu" site = the lab server; at most 4 GPUs; only run in tmux; storage on the shared disk. -->

### Roles
<!-- Optional multi-agent split, e.g.
| Agent | Owns |
|---|---|
| Claude | experiment design, benches/, protocols, AGENTS.md |
| Codex  | plugins/ (code), server operations, independent review |
| Gemini | analysis notebooks and figures under analysis/ |
Anything outside your row: request it in HANDOFF.md. -->

### Language
<!-- e.g. "Reports to me in Chinese; code, configs and logs in English." -->
