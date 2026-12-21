# Architecture

## Three places

| Place | Holds | In git | Where |
|---|---|---|---|
| **framework** | `vexp/`: ladders, runner, scorers, stats, checks, CLI, workspace template | yes (this repo) | anywhere `pip install` puts it |
| **workspace** | `vexp.toml`, `benches/` (specs + evaluation manuals), `models/`, `manifests/`, `plugins/`, `experiments/`, `confirmed.toml`, `DECISIONS.md`, `AGENTS.md`, `RUNLOG.md`, `HANDOFF.md` | yes (the user's repo, private or public) | user's choice; one checkout per site |
| **storage** | `datasets/`, weights, `runs/`, `logs/` | never | user's choice, per site (laptop dir, GPU server, shared lab disk) |

The framework evolves for everyone; the workspace is one research project; storage is wherever the
bytes already are. Nothing in the framework knows a host name or a path.

**Configuration is the project.** A workspace is fully described by its files: `vexp.toml` (sites,
defaults, `[confirm]`, optional `[phases]` and `[plans]`, check thresholds), bench and model specs,
plugins for what is project-specific, and the records. The framework enforces the contract around
them: settings that change results need the researcher's recorded yes (`confirm.py`), results-grade
runs wait for the right phase, and agents read the rules from the workspace's `AGENTS.md`, whose core
block the framework versions. Project code never goes into the framework; improvements every
project would want come back as modular framework changes (a module + a config key + docs + tests).

## Sites

A site is a machine the workspace is checked out on:

```toml
[sites.local]
role = "dev"                       # tests and small checks only
storage = "./storage"

[sites.gpu]
host = "lab-gpu"                   # alias from your own ~/.ssh/config
role = "compute"
workspace = "/abs/path/my-diag"    # this repo, checked out there
storage = "/abs/path/storage"
gpu_limit = 4
# vexp = "/abs/path/venv/bin/vexp" # optional: the vexp command there (default: `vexp` on its PATH)
```

- Current site: `$VEXP_SITE`, else `defaults.site`.
- Workspace root: `$VEXP_WORKSPACE`, else the nearest `vexp.toml` upwards.
- `vexp --on gpu <verb> ...` runs `cd <workspace> && VEXP_SITE=gpu vexp <verb> ...` on that host
  over ssh (BatchMode, all forwarding disabled, arguments quoted, an allow-list of verbs).
  `--detach` starts it in tmux with a log under `<storage>/logs/`; `vexp --on gpu wait <session>`
  blocks until it ends (exit 3 = still running).
- A non-interactive ssh shell often has only the system PATH, so a `vexp` installed in a venv or
  conda env is not found: set the site's `vexp` to its absolute path. Unset, nothing changes.
- Small results travel through the workspace's git (manifests, RUNLOG) or `vexp fetch gpu <run>`
  (copies `run.json` and `predictions.jsonl`).

**Safety contract**: vibe-experiment writes only to the current site's workspace and storage
(`Workspace.write_roots()`, printed by `vexp doctor`). The agent rule block in `AGENTS.md` turns
this into a rule agents follow for everything else they do.

## Core objects

| Object | Defined in | Identity |
|---|---|---|
| **Bench** | `benches/<name>.toml`: data path(s), keys, scorer, judge, protocols, `[source]`, `[method]`; manual `benches/<name>.md` | per protocol: `run_hash` (what changes outputs) |
| **Ladder / manifest** | `manifests/<bench>/<split>.jsonl` + `report.json` + `SHA256SUMS` | sha256 of the split file |
| **Protocol** | `[protocols.<name>]` in a bench spec: prompt, optional system prompt, optional `transform` plugin | part of the run id |
| **Model** | `models/<name>.toml`: kind + settings | hash of output-changing settings only |
| **Run** | `<storage>/runs/<run_id>/` | `<bench>-<protocol>-<model>-<split>-<hash>` |
| **Experiment** | `experiments/EXP-*.md`: hypothesis, runs, paired comparison, conclusion | file in git |
| **Confirmation** | `confirmed.toml` (+ a line in `DECISIONS.md`): bench x protocol, model or phase gate, with the researcher's words | fingerprint of the confirmed settings |

The run hash (`run_id_v2`) covers what changes one sample's output under one protocol: the bench's
data, keys, scorer and judge block, that protocol's prompt / system / transform, the model identity,
the judge model's identity, the manifest checksum. Not provenance or documentation (`[source]`,
`[method]`), not other protocols, not sampling parameters (the manifest checksum covers which samples),
not transport (concurrency, timeouts). Changing any of the former gives a new run directory; outputs
are still reused by input, so a new run id costs no model calls for inputs already answered.

A confirmation fingerprint is the run hash plus the sampling parameters (budgets, holdout, seed,
stratum / group / balance keys, `max_per_group`): what the researcher decides.

## Run lifecycle

```
vexp run -b B -m M -s S [-p P] | --plan NAME [--dry-run]
  ├─ load spec, manifest, model; compute run id
  ├─ refuse unless confirmed (splits above smoke) and the phase allows the split; take the run's lock
  ├─ skip samples already scored; retry previous infrastructure errors
  ├─ reuse model outputs: same model identity + same input (prompt, images, system) in any earlier
  │  run → copy the output, re-score it with the current scorer, mark `reused_from`
  │  (climbing a rung runs only new samples; a scorer change costs no model calls)
  ├─ for each sample (thread pool): render prompt (protocol) → model (sees the sample without its gold
  │  answer and private_keys; retried with backoff, attempts recorded) → scorer → append record
  ├─ compact predictions.jsonl (one record per sample, manifest order); write run.json with metrics,
  │  workspace git commit + dirty flag, confirmation state; release the lock
  └─ run the registered checks → PASS / WARN / FAIL
```

A model call may return `trace` (a JSON-serialisable dict: routes, tool calls, what it inspected): it is
kept as `model_trace` in the prediction record, and copied along when the output is reused. It changes
no score and no run id.

Infrastructure errors (timeouts, server down) are recorded with status `error`, never scored, retried
on the next run of the same command, and counted (`n_error`) in every table.

## Extension points (`plugins/*.py` in the workspace)

| Decorator | Signature | Use |
|---|---|---|
| `@register_scorer(name, uses_judge=False)` | `(response, sample, bench_spec) -> {parsed, parse_status, correct}` | official parsers, judges; `uses_judge=True` when it calls a judge model (`vexp preview` then skips its gold-answer self-check) |
| `@register_protocol(name)` | `(sample, prompt, protocol_spec) -> (prompt, extra_inputs)` | input conditions: crops, masks, hints, image lists |
| `@register_model_kind(name, identity_keys=())` | `(model_spec) -> callable(prompt, extra) -> {text, ...}` | local checkpoints, agent harnesses, tool loops; `identity_keys`: the kind's output-changing spec keys (join the model identity when set) |
| `@register_prepare(name)` | `(ws, bench_spec, args) -> dict` | raw data (any format) → the JSONL a bench reads (`vexp prepare`) |

Serving (`@register_serving`, `[queue] serving`) has one built-in backend, `vllm` (`vexp/vllm_serving.py`).
The queue also runs **script jobs** (`vexp queue add --script`): git-tracked workspace scripts such as
training or checkpoint merging, given `CUDA_VISIBLE_DEVICES` within the site's `gpu_limit`.

Plugins are the workspace's own code. Keep unpublished methods there; the framework never needs to
know them.

## Checks

`vexp/checks.py` registers rules with `@run_check` / `@ws_check`; each returns PASS / WARN / FAIL with
the flagged samples. Thresholds live in `[checks]` of `vexp.toml`.

| Run checks | Workspace checks (`doctor`) |
|---|---|
| coverage, unparsed rate, empty output, truncation, answer bias, manifest unchanged | sites and write roots, benches + data + manifests + `[method]` + manual, models, confirmations, credentials, agent rule version |

## Design rules for contributors

1. Standard library only in the core.
2. Every routine operation is a verb with a section in `docs/COMMANDS.md` (enforced by a test).
3. Every comparison or check prints a verdict; no raw id dumps for people to compare.
4. No path, host or user name in the framework or its templates (enforced by a test).
5. Anything ported from an external method cites its source (repo, file, commit) in the docstring.
