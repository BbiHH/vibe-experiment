# Roadmap

vibe-experiment ships the idea first and improves in the open. This page says what comes next and the
rule that decides what does *not* come in.

## The rule: keep the core small

Being light is the product. The core stays standard-library only and small enough to read in an
afternoon: ladders, runner, scorers, stats, checks, verbs, agent rules. Anything heavy (model
serving, image processing, adapters for official evaluation code) is an optional extra or a plugin,
never a core dependency. (The LLM judge made it into the core because it is small and needs nothing
new: a judge is just another model spec.) A feature that makes vibe-experiment feel like an eval harness is
the wrong feature.

## Next (v0.2): the first 30 minutes

The goal: a new user points vibe-experiment at a real model and a real benchmark and gets a verdict in
one sitting, with their agent doing most of the work.

- **Hugging Face import** (shipped in 0.1: `vexp new-bench <name> --from hf:<org>/<dataset>`): next,
  pinning an older revision, a `vexp preview` that renders a few prompts for a person to check, and
  shareable recipes so a benchmark is set up once for everyone.
- **Probe sets**: your own prompts as a first-class bench, with or without gold answers (rule checks,
  an LLM judge, or labels you add by hand). `capture` copies interesting cases from any run into a
  personal probe set, so the failures you find become the tests you keep.
- **LLM-judge scorers** (shipped in 0.1: `scorer = "llm_judge"` with a verdict cache, the judge in the
  run identity): next, official judge prompts as ready-made bench recipes.
- **`--json` and a quiet mode on every verb**, stable exit codes, so agents read results, never parse
  text, and spend as few tokens as possible doing it.
- **Agent skills** (shipped in 0.1: `vexp skill --install`): next, slash commands for the common
  questions and a skill check in `vexp doctor` that warns when an installed copy is older.
- **A real-model demo**: a five-minute walkthrough on a public benchmark through an
  OpenAI-compatible API.
- **A measured comparison**: the same research questions answered by the same agent with and without
  vexp, reporting tokens, wall time, tool calls and whether the conclusion was right.

Shipped toward v0.2 (proposal `docs/design/v0.2-workspace-contract.md`): enforced confirmations
(`vexp confirm`, `DECISIONS.md`), framework / workspace isolation in the core rules, optional
`[phases]` with `vexp gate`, `[plans]`, `vexp prepare`, `vexp preview`, evaluation manuals
(`vexp manual`, `[method]`), and a runner with `run_id_v2`, hidden gold, retries, locks and
`--dry-run`. Still open from that proposal: `--repeats` (sampling several times per sample).

## Then (v0.3): analysis and records

- **Failure tagging**: agents tag wrong cases with failure types; `table` reports counts per type
  with CIs, so "where does it fail" becomes a table instead of anecdotes.
- **Experiment cards** (shipped in 0.1: `vexp card`; `DECISIONS.md` written by `vexp confirm`): next,
  link each card to the decisions it depends on.
- **Rescoring** (shipped in 0.1: outputs are reused by input and re-scored, judge verdicts cached).
- **Job records and `query`**: one record per batch of runs, and a filter over samples that replaces
  ad-hoc scripts.
- **Job queue** (shipped in 0.2: `vexp queue`, a daemon per site runs jobs; skip / cancel one job).
- **Model-server lifecycle** (extra): start and stop vLLM / SGLang within a site's GPU budget, and
  plans that chain serve, run, stop, check. The queue's `@register_pre_job` hook is the attachment
  point: a built-in `ensure_model` would start the endpoint before a job and count its `--gpus`.
- **Clustered statistics** (shipped in 0.1: a cluster-bootstrap CI in `compare` for benches with a
  `group_key`): next, clustered CIs on single-run accuracies.

## Later

- **Shared bench recipes**: community bench cards (pinned source, official prompt and parser with
  citations, known deviations), sharing configs, never data.
- **Agreement reports**: how well each rung tracks the full benchmark, measured on a few models.
- **Multi-turn and tool-use protocols** for agentic and "thinking with images" models.
- **An MCP server** exposing the verbs to any agent.

Have a use case this does not cover? Open an issue: the roadmap follows what researchers need.
