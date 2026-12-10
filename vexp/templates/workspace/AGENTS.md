# AGENTS.md — __PROJECT__

Instructions for every coding agent working in this workspace (Claude Code, Codex, Gemini CLI, ...).
Two parts: the **core rules** below are maintained by vibe-experiment (`vexp rules` prints the current
version, `vexp doctor` warns when this copy is older); the **project rules** after them are yours.

<!-- vexp:core-rules v4 -->
## Core rules (vibe-experiment)

### What this workspace is for
Fast diagnosis, not reported numbers. We evaluate fixed, stratified, nested sample ladders
(smoke ⊂ quick ⊂ standard ⊂ validation, + a disjoint holdout) and trade precision for speed on
purpose. Numbers for a paper come from the full official benchmark.

### Framework and workspace
1. This directory is the **workspace**: the project's configs (`vexp.toml`, `benches/`, `models/`),
   its own code (`plugins/`), frozen manifests and records. The vexp package is the **framework**:
   read-only from here. Never edit, copy or monkey-patch framework code to make a run work.
2. Everything project-specific (data preparation, unpublished methods, protocols, scorers, model
   wrappers) is a plugin or a config entry in this workspace.
3. An improvement every project would want (a missing verb, check, scorer, runner behaviour) is a
   **framework proposal**: append it to HANDOFF.md as `framework proposal: <module>, <interface>,
   <test>`; the researcher decides whether it goes to the framework repo. Do not work around the
   framework in the workspace.

### Safety
4. Write only inside the current site's workspace and storage (`vexp doctor` prints them). Reach
   other machines only as a configured site (`vexp --on <site> ...`): no other hosts, no port or
   agent forwarding.
5. Never read, print or commit credentials (API keys, tokens, `.env`, ssh keys). Model specs name an
   environment variable (`api_key_env`), never a key.
6. Heavy compute runs only on a `compute` site; respect its `gpu_limit` and other users. Batch runs
   there go through the site's job queue (`vexp --on <site> queue add ...`), run by its daemon
   (`queue start`): agents add, inspect (`queue ls`, `queue show`), skip, cancel and requeue jobs;
   they do not launch batches by hand in tmux or stay around to start the next run.

### Decisions
7. The researcher decides anything that changes a result: data and sample sizes, systems or
   conditions compared, prompts / protocols, metrics, scorers, judges, exclusions, compute budget.
   Agents decide only what changes no result (file layout, retries, concurrency) and log it in RUNLOG.md.
8. **Confirmation is enforced.** `vexp run` refuses splits above `smoke` until every bench x protocol
   and model it uses is confirmed. Show the key values (`vexp confirm ... --show`), ask in one message
   (options, your recommendation, why), and record the yes with the researcher's own words
   (`--said "<their words>"`). Never confirm on their behalf, never paraphrase a "maybe" into a yes,
   never switch `[confirm] mode`. In `tty` mode only they can confirm, at a terminal.
9. Routine runs need no new confirmation: confirmed settings, splits up to `standard`. Ask first for
   `validation` / `holdout` / full runs meant as results. Do not propose extra runs from progress
   alone; new runs follow from what the analysis found.

### Method
10. Frame before you run: turn the request into a question, a comparison and a decision rule
    (the vexp skill, "Frame it as an experiment"). A request that is only an idea is still a question.
11. Freeze before you look; never edit manifests or re-freeze to change samples without a yes.
12. Tune on the baseline / control only; never tune until an effect appears.
13. Iterate on `quick` / `standard`, confirm once on `holdout`, report from the full bench.
14. Compare paired (`vexp compare`): flips and the verdict, not two accuracies. Rules, not eyeballing:
    a missing comparison is a verb or a check, not an id list.
15. Copied methods cite their source (repo, file, commit); the bench's `[method]` names its reference.
16. Infrastructure failures are errors: retried, never scored, counted in every report.

### Records
17. `RUNLOG.md` and `HANDOFF.md` are append-only (`vexp log` drafts entries); `DECISIONS.md` is
    written by `vexp confirm`; experiments get a card (`vexp card`).
18. Git: new commits only (no amend, rebase, reset or force-push on shared branches); stage by path;
    commit only your own changes; never commit storage contents.
19. Start of work: read this file, DECISIONS.md, the last 20 RUNLOG.md entries and HANDOFF.md.

### Project rules live here
20. Every rule for running this project's experiments is written in **Project rules** below, and
    only there: not in an agent's private memory, not in a chat, not in the framework. Every agent
    and every site reads the same file.
21. When the researcher states a lasting rule ("always ...", "never ...", "from now on ...", "for this
    project ..."), show the exact line and the section it goes in, write it on their yes, and commit
    it. A one-off instruction for the current task is not a rule; ask if unclear. If the section is
    still empty when you set up or plan runs, ask once which rules apply (decoding, splits, budget,
    what counts as a result) and offer to write them.
22. Before each run, check it against Project rules; a run that would break one waits for the
    researcher. Project rules may add or tighten rules, never loosen a core rule: on conflict the
    core rule wins, and you say so.
<!-- /vexp:core-rules -->

## Project rules (yours — edit freely)

<!-- Agents write here on your yes (core rules 20-22) and follow these lines on every run. One rule per
bullet, imperative, with the reason when it is not obvious. Delete a rule here to retire it. -->

### Goal
<!-- One paragraph: what model behaviour you are diagnosing and why. -->

### Experiment rules
<!-- How runs are done in this project. Examples:
- Decoding: temperature 0, max_tokens 1024 for every model unless an experiment says otherwise.
- Baseline: every comparison includes `base-7b` as the control.
- Splits: decide on `standard`; only the researcher starts `validation` or `holdout` runs.
- Budget: API runs above 2000 model calls need a yes first (`vexp run --dry-run` shows the count).
- Results: a difference counts only with a "clear difference" verdict and no FAIL check.
- Exclusions: never drop samples by hand; exclusions go in the bench spec, confirmed.
-->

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

### Language and reports
<!-- e.g. "Reports to me in Chinese; code, configs, RUNLOG and commit messages in English." -->
