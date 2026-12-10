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

## `doctor`
`vexp doctor` — workspace checks: current site and the only paths vibe-experiment writes to, bench specs,
data present on this site, manifests intact (checksums, nesting, holdout disjoint), model specs,
credential-like files or strings, agent-rule block version. PASS / WARN / FAIL.

## `list`
`vexp list` — benches (protocols, frozen splits), models, sites (current one starred).

## `freeze`
`vexp freeze <bench>[,<bench>] [--force] [--seed N]` — build the ladder (smoke ⊂ quick ⊂ standard ⊂
validation, holdout, full) and write `manifests/<bench>/` with `report.json` and `SHA256SUMS`.
Refuses to overwrite a frozen bench without `--force`. Commit the result.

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

## `rules`
`vexp rules` — print the current core agent-rules block, to paste into an older `AGENTS.md`.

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
