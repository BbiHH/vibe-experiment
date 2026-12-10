# vibe-experiment commands

Every routine operation is one verb. Put `--on <site>` before the verb to run it in the workspace
checkout on that site over ssh (`--detach` to start it in tmux with a log). Comma-separated lists
are accepted wherever a bench, model, split or protocol is named. Exit codes: 0 OK, 1 a check
FAILed, 2 configuration error, 3 still running (`wait`).

Run references (`show`, `cases`, `compare`, `check`, `log`) accept a full run id or any unique
suffix / substring of one, e.g. `mock-a-standard`.

## `init`
`vexp init <dir> [--project NAME] [--storage PATH] [--example]` — create a workspace from the
template: `vexp.toml`, `AGENTS.md` (core rules + project section), `CLAUDE.md` / `GEMINI.md`
pointing to it, `RUNLOG.md`, `HANDOFF.md`, `benches/`, `models/`, `manifests/`, `plugins/`,
`experiments/`, `.gitignore`. `--example` adds a toy bench, two mock models and toy data in storage.
`<dir>` may be an existing project (`vexp init .`): no existing file is overwritten. An existing
`AGENTS.md` gets the core-rules block on top and its text becomes the project rules; `.gitignore`
gets the missing lines; `CLAUDE.md` / `GEMINI.md` get a pointer to `AGENTS.md`. Refuses if `vexp.toml`
already exists. `--dry-run` writes nothing and lists each file as new, kept, or kept with what would
be added: show it to the researcher before initialising an existing project.

## `doctor`
`vexp doctor` — workspace checks: current site and the only paths vibe-experiment writes to, bench specs,
data present on this site, manifests intact (checksums, nesting, holdout disjoint), model specs,
credential-like files or strings, agent-rule block version. PASS / WARN / FAIL.

## `list`
`vexp list` — benches (protocols, frozen splits), models, sites (current one starred).

## `freeze`
`vexp freeze <bench>[,<bench>] [--force] [--seed N]` — build the ladder (smoke ⊂ quick ⊂ standard ⊂
validation, holdout, full) and write `manifests/<bench>/` with `report.json` and `SHA256SUMS`.
Refuses to overwrite a frozen bench without `--force`. Commit the result. Seed: `--seed`, else the
bench's `seed`, else `defaults.seed`. Warns when the data is too small (empty holdout, rungs that are
all the whole pool).
`vexp freeze <bench> --adopt` — for a bench whose spec sets `manifests = "<dir>"` (sample sets frozen
earlier, e.g. by another tool: one `<split>.jsonl` per split with `sample_id`): check the nesting and
write `SHA256SUMS` and `report.json` into that directory; nothing is drawn and the samples stay the
same. Such a bench is never re-drawn: `freeze` without `--adopt` refuses.

## `budgets`
`vexp budgets` — per split: size, 95% CI half-width of an accuracy, and the smallest paired
difference that can reach p < 0.05. Tells you which rung can answer your question.

## `run`
`vexp run -b BENCH -m MODEL [-s SPLIT] [-p PROTOCOL] [-j CONCURRENCY]` — run every combination,
score, write `<storage>/runs/<run_id>/`, then run the checks. Re-running the same command resumes
(finished samples kept, infrastructure errors retried). A model output is never paid for twice: if
any earlier run of the same model identity saw the exact same input (prompt, images, system), its
output is reused and re-scored with the current scorer (`reused_from` in the record). So climbing from
`quick` to `standard` only runs the new samples, and changing a parser, scorer or answer key makes a
new run with zero model calls. Default split `quick`, default protocol
the bench's `default_protocol`.

Runs above `smoke` refuse to start until every bench x protocol and model they use (the judge model
included) is confirmed (`vexp confirm`); all combinations are checked before any starts. Failed model
calls are retried (`[defaults] retries`, default 2, with backoff) and every attempt is recorded. The
model never receives the gold answer or the bench's `private_keys` (mock models excepted). A lock
file keeps two processes from running the same run. `--dry-run` prints, per run, its id, samples
already done, outputs reusable from other runs, the model calls it would make and what is not
confirmed, and runs nothing. `--plan NAME` takes bench, model, protocol and split from
`[plans.NAME]` in `vexp.toml` (flags given on the command line win). With `[phases]`, results-grade
splits (`validation`, `holdout`, `full`) are refused before the phase named by `results_from`.

## `runs`
`vexp runs [--bench B] [--model M] [--split S] [--protocol P]` — list runs with accuracy ± CI.

## `table`
`vexp table [filters] [--by-stratum]` — Markdown results table: accuracy with 95% CI, scored / total,
errors, unparsed; per-stratum rows with `--by-stratum`.

## `show`
`vexp show <run>` — print a run's `run.json` (settings, identity hashes, metrics).

## `cases`
`vexp cases <run> [wrong|unparsed|error|right] [--stratum S] [-n N] [--width W]` — the samples to
read: id, stratum, gold, parsed answer, response (truncated).

## `compare`
`vexp compare <runA> <runB> [--show N] [--json]` — paired comparison on common samples: 2×2 flip
table, accuracy change, exact McNemar p and a verdict ("clear difference", "likely difference", "not
distinguishable at this budget"), identical-text count, first N gained / lost ids.

## `check`
`vexp check <run> [<run> ...]` — registered run checks: coverage, unparsed rate, truncation,
answer bias, manifest unchanged since the run. Exit 1 on FAIL.

## `log`
`vexp log <run> [...] [--title T] [--who W] [--command CMD] [--append]` — draft a RUNLOG.md entry
(date, site, workspace commit, each run's accuracy and check verdict); `--append` writes it.

## `card`
`vexp card "<question>" <control-run> <run> ...` — write `experiments/EXP-NNN-<slug>.md`: the runs with
95% CIs and checks, every run compared paired against the first (flip table, McNemar verdict),
per-stratum deltas, and Hypothesis / Conclusion sections to fill in. Appends one line (id, date,
question, result) to `experiments/INDEX.md`. Runs on a different bench or split are listed but not
compared.

## `new-bench`
`vexp new-bench <name>` — write a commented `benches/<name>.toml` stub.
`vexp new-bench <name> --from hf:<org>/<dataset> [--config C] [--split S] [--sample N]` — import a
Hugging Face dataset split through the public dataset viewer API (standard library only): rows go to
`<storage>/datasets/<name>/<split>.jsonl`, image columns are downloaded to `images/`, and the stub is
pre-filled with guessed keys (id, stratum, options, answer, image, scorer), the dataset revision and
license. Guesses change results: confirm them before `vexp freeze`. `--sample N` keeps a seeded random
subset; `--token-env` names the env var holding a token for gated datasets.

## `new-model`
`vexp new-model <org/name>` — write an OpenAI-compatible `models/<name>.toml` stub.

## `prepare`
`vexp prepare BENCH` — run the bench's `prepare = "<step>"`, a function registered in the workspace
with `@register_prepare("<step>")` (`fn(ws, spec, args) -> dict`) that turns raw data into the JSONL
the bench reads, with `prepare_args` from the spec. Afterwards the data must load; a record (step,
args, source, row count, site, time) is written next to the data as `PREPARED-<bench>.json`. For
Hugging Face datasets use `new-bench --from` instead.

## `gate`
`vexp gate [pass --said "<the researcher's words>"]` — with `[phases]` in `vexp.toml`
(`order = [...]`, `results_from = "<phase>"`), print the phases with the current one marked and
whether results-grade runs are allowed. `gate pass` ends the current phase; like `confirm`, it needs
the researcher's words in `record` mode and a person at a terminal in `tty` mode, and is recorded in
`confirmed.toml` and `DECISIONS.md`. Without `[phases]` there are no phases and nothing is gated.

## `preview`
`vexp preview BENCH [-p PROTOCOL] [-n 3]` — print a few rendered prompts (frozen `quick` order) with
their gold answers, then two checks: every prompt renders (FAIL lists the samples that do not), and the
scorer accepts a gold-shaped reply (`Answer: C`, `<answer>…</answer>`, the bare answer, …) on each
sample (WARN lists the ones it rejects, usually a wrong `answer_key` or `options_key`). `llm_judge`
is skipped: the judge is not called. Run it before `confirm` and `freeze`.

## `manual`
`vexp manual [BENCH,...]` — write or refresh `benches/<name>.md`, the bench's evaluation manual:
source and license, the `[method]` reference and deviations, scorer and judge, keys, the frozen
splits per stratum, every protocol's prompt, the preview checks and the runs so far. The generated
part is rebuilt each time; the sections the researcher writes (what it measures, known issues) are
kept. `vexp doctor` warns when a bench has no `[method]` reference or no manual.

## `confirm`
`vexp confirm -b BENCH [-p PROTOCOLS] -m MODELS (--show | --said "<the researcher's words>")` — record
the researcher's yes for settings that change results. `--show` prints the key values (data, source,
keys, sampling, scorer, prompt, judge, method reference, risks; or a model's identity settings and
defaults) to put in front of the researcher, and records nothing. In `[confirm] mode = "record"`
(default) `--said` records the confirmation with their own words in `confirmed.toml` and a line in
`DECISIONS.md`; in `mode = "tty"` only a person at a terminal can confirm (they type `yes`); `off`
disables confirmation. A confirmation is a fingerprint: change a confirmed setting and it no longer
counts. `vexp confirm --list` shows what is confirmed, changed since, or not confirmed. Confirm in the
local checkout and commit `confirmed.toml`: a remote site reads it from its own checkout of the
workspace (`confirm` and `gate` do not run with `--on`).

## `rules`
`vexp rules` — print the current core agent-rules block. `vexp rules --update` replaces the core block
in this workspace's `AGENTS.md` with the current version and leaves the project rules (everything
outside the `vexp:core-rules` markers) untouched; review the diff and commit. `vexp doctor` warns when
the block is older and reminds you while the project rules are still empty.

## `skill`
`vexp skill` — print the agent skill (`SKILL.md`): how a coding agent turns a model question into a
few `vexp` commands and a five-line verdict, without writing eval scripts.
`vexp skill --install` copies it to `~/.claude/skills/vexp/` (Claude Code) and `~/.agents/skills/vexp/`
(Codex, Gemini CLI), so every agent session can use it; re-running only rewrites a changed copy.
`--dir .` installs into the current project only; `--agents claude` limits the targets.

## `wait`
`vexp --on <site> wait <session> [--max-wait SECONDS]` — block until a detached tmux session ends;
exit 3 if it is still running after `--max-wait` (call again).

## `fetch`
`vexp fetch <site> <run_id> [...]` — copy `run.json` and `predictions.jsonl` of named runs from a
site's storage into the local storage, so `table`, `cases` and `compare` work locally.
