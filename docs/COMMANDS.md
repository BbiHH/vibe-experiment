# vibe-experiment commands

Every routine operation is one verb. Put `--on <site>` before the verb to run it in the workspace
checkout on that site over ssh (`--detach` to start it in tmux with a log). Comma-separated lists
are accepted wherever a bench, model, split or protocol is named. Exit codes: 0 OK, 1 a check
FAILed, 2 configuration error, 3 still running (`wait`).

Run references (`show`, `cases`, `compare`, `check`, `log`) accept a full run id or any unique
suffix / substring of one, e.g. `mock-a-standard`; a rung's alias works in place of its name
(`mock-a-quick` finds `...-mock-a-n64-...`).

**Split names.** `[defaults] budgets` (or a bench's own `budgets`) sets the ladder rungs, in one of
two forms:
- `budgets = [4, 64, 256, 512]`: size-named rungs `n4`, `n64`, `n256`, `n512`, aliased by rank to
  `smoke`, `quick`, `standard`, `validation` (a fifth rung or more has no alias). Each rung is capped
  at the pool minus the holdout (`rungs_v2`): a rung asking for more is the whole non-holdout pool,
  shown as `all (N)` in `freeze`, `table`, `log` and run records, and every capped rung resolves to
  the first one (same samples, same run).
- `budgets = { smoke = 4, quick = 32, standard = 64, validation = 128 }`: named rungs, as before
  (the default; existing workspaces keep their names and run ids).

Everywhere a split is taken (`run`, `queue add`, `--split` filters of `runs` / `table`, run refs,
`budgets`) a rung's name and alias are the same split and resolve to one run id. Rules go by rank:
the rank-1 rung (`smoke`) needs no confirmation; `validation` (rank 4), larger rungs, `holdout` and
`full` are results-grade for `[phases]`. Changing the budgets changes results, so the bench needs a
new `vexp confirm`. run.json records `split` (the rung's name), `split_alias`, `split_n`,
`split_capped`, `split_label` and `manifest_version`.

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
`vexp freeze <bench> --extend` — after changing the budgets (e.g. `[4, 32, 64, 128]` named rungs to
`[4, 64, 256, 512]`), write the next manifest version, `manifests/<bench>/v2/` (then `v3`, ...), and
point `manifests/<bench>/CURRENT` at it. The old version's largest rung stays the prefix of the new
order, so every old rung is the prefix of every new rung at least as large (new `quick` n64 = old
`standard` 64; new n256 = old `validation` 128 + 128 new); new samples are drawn (`extend_v1`) only
from samples and groups that neither the old rungs nor the holdout touch, with the bench's
`stratum_key` / `group_key` / `balance_key` (from the spec, else the old version's `report.json` or
`manifest_meta.json`) and seed; the holdout and `full` are copied unchanged. The report records the
parent version and its checksums. Refuses when the new largest rung is smaller than the old one (it
never drops or reorders samples). Old version directories, adopted ones included, are never modified,
and `freeze --force` refuses once a bench has versions. Runs record their `manifest_version`, so an
old run's `manifest_unchanged` check keeps reading its own version.

## `budgets`
`vexp budgets` — per rung (name and alias): size, 95% CI half-width of an accuracy, and the smallest paired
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
`vexp table [filters] [--by-stratum] [--all] [--metrics M,...]` — Markdown results table: accuracy with
95% CI, scored / total, errors, unparsed; per-stratum rows with `--by-stratum`. Of the runs with the
same bench, protocol, model, split and manifest version only the last finished one is shown, with a
count of the older ones; `--all` shows every run. `--metrics` (default `[table] metrics`) adds columns
with the mean of a per-sample count that predictions carry: `n_tool_calls` is `mean_tool_calls`; a
count named `n_<x>_correct` is shown as a rate in %. Reads the results index, updated first.

## `index`
`vexp index [--rebuild | --schema]` — bring `<storage>/results.sqlite` up to date with the run records
and print what was read. The index is derived: run directories and `adopted.toml` stay the source of
truth, and the file can be deleted at any time. Only runs whose files changed are read again;
`--rebuild` reads all. `table` and `query` update it by themselves, so calling `index` is never
required. Exit 1 when a run could not be read (named on stderr, the others are indexed).
`--schema` prints tables and views: `runs`, `metrics`, `strata`, `predictions` (no response text: see
`cases`), `adoptions`; views `latest` (superseded runs left out), `leaderboard`, `flips` (every ordered
pair of current runs of a bench and split on their common samples: n, gained, lost, delta).

## `query`
`vexp query "<SELECT ...>" [--format md|csv|json] [-n ROWS]` — one read-only SQL query on the index
(anything that writes is refused). Rates are fractions, as in `run.json`. `mcnemar(gained, lost)` gives
the exact p of `vexp compare`. Examples:

```bash
vexp query "SELECT bench, protocol_b, n, gained, lost, delta, mcnemar(gained, lost) AS p FROM flips
            WHERE model_a = 'base' AND model_b = 'base' AND protocol_a = 'direct' AND split = 'n256'"
vexp query "SELECT p.sample_id, COUNT(*) AS wrong FROM predictions p JOIN latest r USING (run_id)
            WHERE r.bench = 'mmlu-pro' AND p.correct = 0 GROUP BY p.sample_id ORDER BY wrong DESC" -n 20
```

Many comparisons at once find some small p by chance: use `flips` to look for candidates, then confirm
the chosen one on `holdout`.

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
(date, site, workspace commit, each run's accuracy and check verdict); `--append` writes it. For
batches run by the queue, `vexp queue log` drafts the entry from the queue's events instead.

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

## `adopt`
`vexp adopt -m MODELS (--show | --said "<the researcher's words>")` — after a model gets a `[serve]`
table (its identity changes), let its earlier runs count for the new identity, so their outputs are
reused instead of asked again. Candidates are this model's runs under the identity it has without
`[serve]`; the serving backend (`[queue] serving`) must vouch for each run with
`verify_adopt(group, runs) -> {run_id: (ok, reason)}` from its own evidence (server logs, launch
records); runs it cannot vouch for are refused and listed. `--show` prints the check and records
nothing; the yes is recorded as for `confirm` (record mode: `--said`; tty mode: at a terminal) in
`<storage>/adopted.toml`, beside the runs, and the command prints the DECISIONS.md line to add. Run it
where the runs are (`vexp --on <site> adopt ...`).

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
exit 3 if it is still running after `--max-wait` (call again). Given a queue job id (`j7`) instead,
it waits until that job reaches a final state: exit 0 for done / skipped / cancelled, 1 for failed,
3 if still queued or running.

## `assets`
Datasets and model weights that several projects on a site share, downloaded once at a pinned
revision and kept exactly as published (archives are not extracted). Switched on per site with
`shared = "/abs/path"` in `[sites.<name>]`; registered assets are never changed or removed by vexp.

`vexp assets add --hf ORG/REPO --kind dataset|model [--revision REV] [--name NAME] [--used-by a,b]
[--token-env HF_TOKEN] [-j 4] [--dry-run]` — resolve `REV` (default `main`) to its commit, download
every file into `<shared>/.incoming/<kind>s/<name>` (resumable: run the same command again after an
interruption), check each file against the Hub's record (LFS sha256, or the git blob id for small
files), then rename it into `<shared>/<kind>s/<name>` (default name `<repo>@<rev8>`), make its files
and directories read-only, write `<shared>/checksums/<kind>s__<name>.sha256` and register source,
revision, path and checksums in `<shared>/ASSETS.json`. The workspace keeps no copy. A mismatch adds
nothing (the download stays in `.incoming`); an existing name at another revision is refused; the same
name at the same revision is a no-op. Long downloads: `vexp --on <site> --detach assets add ...`. `HF_ENDPOINT` selects a mirror;
the token is sent only to the Hub host, never on redirects.

`vexp assets ls` — one row per registered asset: name, source, revision, size, projects using it.

`vexp assets check [--full]` — PASS / WARN / FAIL per asset: the path is a real directory and every
file of its sha256 list is there (`--full` re-hashes every file). Exit 1 on FAIL.

## `fetch`
`vexp fetch <site> <run_id> [...]` — copy `run.json` and `predictions.jsonl` of named runs from a
site's storage into the local storage, so `table`, `cases` and `compare` work locally.

## `queue`
A job queue on a site: a long-running daemon runs batches, so no agent has to stay around to wait and
launch the next run. Agents and the researcher add, inspect, skip, cancel, requeue and re-prioritise
jobs. Every action works with `--on <site>` (it runs in the site's checkout, against the site's
storage). Use the queue for batch runs on a compute site; `vexp run` stays for small local runs.

A **job** is one (bench, protocol, model, split): the unit `vexp run` resolves to one run id, or a
**script job** (below): one git-tracked script of the workspace with its arguments.
States: `queued` → `running` → `done` | `failed` | `cancelled`; `queued` → `skipped` | `cancelled`.
`done` means `vexp run` finished (exit 0, or 1 when a check FAILed and the run was written: see the
`checks` column); `failed` means it could not run (configuration error, crash, failing pre-job hook,
service that did not start) on any of its tries (see "Retries"). Infrastructure
errors on single samples are retried by the runner (`[defaults] retries`), never scored, and shown in
the `errors` column; `requeue` retries what is left.

`vexp queue add -b BENCH -m MODEL [-s SPLIT] [-p PROTOCOL] [--plan NAME] [--priority N] [-j N] [--gpus N]
[--note TEXT]` — one job per combination of the comma lists (default split `quick`, default protocol
the bench's `default_protocol`). The same gate as `vexp run`, at enqueue time: every combination must
resolve (bench, protocol, model, frozen split) and be confirmed (`vexp confirm`) and allowed by the
phase, or nothing is added. A combination already queued or running is not added twice. Higher
`--priority` runs first; equal priorities run in the order added. `-j` is passed to `vexp run -j`.
`--gpus` is how many GPUs the job holds (default 0; see the daemon).

`vexp queue add --script PATH [--gpus N] [--priority N] [--note TEXT] -- ARGS...` — a **script job**:
training, checkpoint merging or any other step that should share the queue, `gpu_limit`, logs,
retries, `skip` / `cancel` / `requeue` and the daemon with evaluation jobs. `PATH` is relative to the
workspace and must be tracked by git with no uncommitted change (refused otherwise); the job records
the path, the workspace commit and the script's blob id, and every event about it carries them. At
launch the script is checked again: changed since `add` (another blob) or modified → the try fails
(`add` it again to run the new version). It runs as `PATH ARGS...` when executable, else
`bash PATH ...` for `.sh` and `python PATH ...` (vexp's interpreter) for `.py`, in the workspace, in its
own process group, never through a shell: arguments arrive verbatim (each must be one line). The
daemon sets `CUDA_VISIBLE_DEVICES` to `--gpus` GPU ids that are idle (the serving backend's
`idle_gpus`, else `nvidia-smi`) and held by no service and no other job, within `gpu_limit` together
with the GPUs services hold; with `--gpus 0` it is empty (no GPU visible). A job that does not fit
waits; when idle GPUs cannot be told, script jobs that need GPUs wait (WARN in the daemon log). Running
services are not drained for a script job, but while one waits no new service takes the GPUs it
needs (at equal or higher priority). Also set: `VEXP_JOB`, `VEXP_SITE`, `VEXP_WORKSPACE`,
`VEXP_STORAGE`. Exit 0 is `done`, anything else a failed try (retried up to `max_attempts`, like any
job). Every try and `requeue` run the same command: the script resumes its own work (checkpoints).
The same script with the same arguments is not queued twice. Pre-job hooks do not run for script
jobs. `-b / -m / -s / -p / --plan / -j` cannot be combined with `--script`.

`vexp queue ls [--all]` — the daemon's state (running / paused / stopping / not running) and one row
per job: state, priority, its place in line, samples done / total, errors, elapsed, ETA (running jobs,
from the rate since it started) and the result (accuracy and check verdict, the error of a failed job,
the note of a skipped or cancelled one). Finished jobs beyond the last 10 are hidden without `--all`.

`vexp queue show <job> [-n LINES]` — one job in detail: run id, settings, progress, times, attempts,
result or error, its events, and the last lines of its log (`<storage>/queue/logs/<job>.log`).

`vexp queue skip <job> [--note WHY]` — a queued job becomes `skipped`; nothing else changes.

`vexp queue cancel <job> [--note WHY]` — stop one running job: the daemon signals only that job's
process group (SIGTERM, then SIGKILL after 10 s) within one poll; the other jobs keep running.
Finished samples stay in the run's `predictions.jsonl`, so `requeue` (or a `vexp run` of the same
combination) resumes where it stopped. A queued job is cancelled at once.

`vexp queue requeue <job>` — a `failed`, `cancelled`, `skipped` or `done` job goes back to `queued`
(it resumes its run; retries the errors left in a done one).

`vexp queue edit <job> --priority N` — change a job's priority.

`vexp queue pause` / `vexp queue resume` — while paused, no new job starts; running jobs continue.

`vexp queue start` — start the daemon in a tmux session on this machine (`vexp --on <site> queue
start` for a site), with its output in `<storage>/queue/daemon.log`. Refuses when a daemon is already
running for this storage. `vexp queue daemon [--poll S] [--exit-when-empty]` is the same loop in the
foreground, for your own supervisor (systemd, a batch job) or scripts.

`vexp queue stop [--now]` — the daemon exits after the running job(s) finish; queued jobs stay
queued for the next daemon. `--now` interrupts the running jobs instead (finished samples are kept),
puts them back in the queue, and exits. A daemon killed by a signal (SIGTERM / SIGHUP / SIGINT) does
the same as `--now`; jobs left `running` by a daemon that died are queued again when the next starts.

`vexp queue log [--title T] [--who W] [--append]` — draft a RUNLOG.md entry from the jobs that reached
a final state since the last `--append` (run id, accuracy, scored / total, errors, check verdict,
elapsed; the note of a skipped or cancelled job; the error of a failed one). `--append` writes it.

**The daemon.** Each pass (every `[queue] poll_s` seconds, default 2) it finishes the jobs whose
process ended, handles cancel requests, then starts the next queued jobs by priority, then order
added, while fewer than `[queue] max_jobs` (default 1) run and, when the site sets `gpu_limit`, the
running jobs' `--gpus` stay within it (a job that does not fit waits; a smaller one may start). Each
job runs as `python -m vexp run -b B -p P -m M -s S` in the workspace, in its own process group: the
same code path as `vexp run` (confirmation, reuse of earlier outputs, retries, run lock, checks). The
daemon signals only processes it started.

**Retries.** A failed try (any exit other than 0 or a check FAIL, a pre-job hook error, a service
that did not start) puts the job back in the queue *behind every fresh queued job* (whatever their
priority), so the others take its slot first, after a growing delay: `retry_delay_s` (default 60)
after the first failure, then twice that, four times, ... A job tries `[queue] max_attempts` times
(default 3) in all; after the last it stays `failed` with its last error. Each try resumes the run
(finished samples are kept). `queue ls` shows a waiting retry as `retry N in <time>: <error>`;
`requeue` gives a job `max_attempts` fresh tries. A job waiting for a retry does not start a service.

**Circuit breaker.** When `[queue] breaker_failures` (default 3; 0 turns it off) failures in a row
have the same error signature (the error's first line with numbers and paths blurred), the daemon
pauses the queue and records a `paused` event with the reason, so one configuration bug does not burn
every job. Running jobs continue; `queue ls` shows `queue PAUSED: <reason>`. Fix the cause, then
`vexp queue resume` (which also resets the count). A job that finishes resets the count; different
errors in a row never trip it.

**Pre-job hook.** `[queue] pre_job = ["name", ...]` calls functions a workspace plugin registers with
`@register_pre_job("name")`, `fn(ws, job) -> None`, before each job starts; raising fails that job
with the message. Without a serving backend (below) jobs assume the model endpoint is up, and this
hook is where a workspace checks it.

**Serving groups.** With `[queue] serving = "<backend>"`, the daemon starts and stops model services
itself. A model is served by the queue when its spec has a `[serve]` table holding every server-side
setting: `weights` (required: the served checkpoint) and every server parameter (dtype,
max_model_len, image processor settings such as `max_pixels`, chat template, ...). Generation settings
(temperature, max_tokens, system prompt, prompt format) stay outside `[serve]`: they are per request.
Jobs share a service exactly when their `[serve]` tables are equal (the group key is a hash of
`[serve]`, not the model's name): the same name with another `max_pixels` gets its own service; two
specs differing only in temperature share one. `[serve]` is part of the model identity (server
settings change outputs), so adding it changes that model's run ids and needs a new `vexp confirm`;
specs without it keep theirs. With `like = "<model>"`, a `[serve]` table overrides single keys of the
parent's. Models without `[serve]` run as before.

The daemon, each pass:
- starts a group's service when the group has queued work and GPUs, on GPUs the backend reports idle
  (never on busy ones), within the site's `gpu_limit` minus the `--gpus` of running jobs;
- splits the GPUs equally between the groups with queued or running jobs (one model: all of them;
  two: 2 + 2 of 4; the remainder, and the GPUs when there are more groups than GPUs, go to groups in
  priority order);
- starts a group's jobs only once its service is ready, and passes each job its service's endpoint
  (the backend's `base_url`; `kind = "openai"` models use it instead of their `base_url`);
- stops a service once no queued or running job needs it, which frees its GPUs; all services stop
  when the daemon exits;
- never interrupts a running job to re-split GPUs. When a group has no GPU, the service holding the
  most above its share *drains*: it starts no new job, and once its running jobs finish it stops and
  restarts smaller. A service also drains to restart bigger when free GPUs would at least double it.
  One service drains at a time;
- fails the queued jobs of a group whose service raises on `up`, or is not ready after
  `[queue] serve_timeout_s` (default 1800); `requeue` retries them.
While paused, services with queued work stay up; no new service starts.

**Built-in backend `vllm`.** `[queue] serving = "vllm"` serves `[serve]` models with vLLM, no plugin
needed. Each service given G GPUs runs G // `tensor_parallel_size` replicas of
`vllm serve <weights> --served-model-name <name> ... --host 127.0.0.1 --port <free port>`, each on its
own GPUs (`CUDA_VISIBLE_DEVICES`), in a tmux session `vexp-serve-<storage tag>-<group key>-r<k>`, with
its log in `<storage>/logs/serve-<model>-<key>-r<k>.log`. Ready = every replica's `/v1/models` lists
the served name; a replica that exits fails the group's jobs with the last line of its log. Jobs get
every replica's URL and send requests round robin (`kind = "openai"`). The sessions it started are
recorded in `<storage>/serve/<key>.json`; `down` kills exactly those (never another tmux session or
process). Idle GPUs: less than `idle_mib` MiB used and no compute process (`nvidia-smi`).

What is served comes only from `[serve]`; every key is a vLLM setting or refused (no key is silently
ignored):

| `[serve]` key | vLLM |
|---|---|
| `weights` (required) | the model argument; absolute, or relative to the site's storage / `shared` root when it exists there, else passed as is (a Hub id) |
| `served_model_name` | `--served-model-name` (default: the spec's `model`, else the model's file name; models sharing a `[serve]` table must use the same `model`) |
| `dtype`, `max_model_len`, `gpu_memory_utilization`, `max_num_seqs`, `max_num_batched_tokens`, `revision`, `tokenizer`, `quantization`, `kv_cache_dtype`, `seed`, `generation_config` | `--dtype` ... (underscores become dashes) |
| `limit_mm_per_prompt`, `mm_processor_kwargs` | as JSON, e.g. `limit_mm_per_prompt = {image = 4}` |
| `chat_template` | `--chat-template`; a relative path is a file of the workspace |
| `tensor_parallel_size` | `--tensor-parallel-size`, and GPUs per replica (default 1). A service given fewer GPUs fails to start |
| `trust_remote_code`, `enforce_eager`, `enable_prefix_caching` | `true` adds the flag; `false` leaves vLLM's default |
| `args = [...]` | any other flags, appended verbatim (no shell) |
| `vllm_version` | not passed: `up` refuses unless `<vllm> --version` prints exactly this |

All of `[serve]` is part of the model identity (run ids), so the vLLM version is pinned in results only
through `vllm_version`. How vLLM is started is site configuration, so no path is in a model spec:

```toml
[sites.gpu.vllm]                           # optional; defaults shown commented
executable = "/abs/path/env/bin/vllm"      # default `vllm` on PATH; or python = "/abs/path/env/bin/python"
                                           # (runs `python -m vllm.entrypoints.cli.main`); not both
env = {CPATH = "/abs/path/include", HF_HOME = "/abs/path/hf"}   # extra environment of every replica
# port_start = 8000                        # first port tried; ports in use or recorded are skipped
# idle_mib = 1024                          # a GPU using less memory (and no process) is idle
```

An absolute `executable` / `python` also puts its directory first on the replicas' `PATH`. A
workspace plugin cannot register its own backend under the name `vllm` (a clear error); register it
under another name and select that.

**Backend plugins.** A workspace may implement serving itself with a plugin:

```python
from vexp import register_serving

@register_serving("my_vllm")
def make(ws):
    return MyBackend(ws)   # an object with:
# up(group, gpus)   start the service for group on these GPU ids; return quickly
# ready(group)      None while starting; when ready a dict, e.g. {"base_url": "http://host:port/v1"}
# down(group)       stop it and free its GPUs
# idle_gpus()       optional: GPU ids nobody uses; default `nvidia-smi` (GPUs with no process);
#                   when neither works, no service is started
```

`group` is `{"key", "model", "serve", "spec", "gpus"}` (`spec` is the model spec; `gpus` the GPU ids it
holds). How many replicas a service runs on its GPUs is the backend's choice.

**In-flight budget.** With `[queue] per_gpu_concurrency = N`, a service on G GPUs allows N x G model
requests in flight, shared by all running jobs of its group (16 per GPU on 4 GPUs: 64). Each job's
process takes a slot (a `flock`ed file under `<storage>/queue/inflight/`) around every model call, so
one job alone can use the whole budget and four jobs share it. A served job gets `-j` = the budget as
its thread count unless the job was added with `-j`, which then caps that job alone (within the shared
budget). Judge calls are not counted. Without `per_gpu_concurrency`, jobs use `-j` or
`[defaults] concurrency` as before. Concurrency changes no run id.

`vexp queue ls` lists the services (key, model, GPUs, state: starting / ready / draining, running jobs,
in-flight budget); `queue show` names a job's service.

**Store.** `<storage>/queue/` on the site: `state.json` (jobs, flags, the daemon's pid / host /
heartbeat; every change holds an exclusive `flock` on `.lock`), `events.jsonl` (append-only: added,
started, done, failed, skipped, cancel_requested, cancelled, requeued, priority, paused, resumed,
stop, daemon start / exit), `logs/<job>.log`, `daemon.log`.

```toml
[queue]                    # optional; these are the defaults
max_jobs = 1               # jobs run at once
poll_s = 2                 # seconds between daemon passes (also the cancel latency)
pre_job = []               # @register_pre_job hooks called before each job
# serving = "vllm"         # built-in vllm, or a @register_serving backend: the daemon starts / stops [serve] models' services
# per_gpu_concurrency = 16 # model requests in flight per serving GPU, shared by the group's jobs
# serve_timeout_s = 1800   # a service not ready by then fails its queued jobs
max_attempts = 3           # tries per job before it stays failed
retry_delay_s = 60         # delay before the 2nd try; doubles for each later one
breaker_failures = 3       # pause the queue after this many same-error failures in a row (0: off)
```
