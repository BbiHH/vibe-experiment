# Architecture

## Three places

| Place | Holds | In git | Where |
|---|---|---|---|
| **framework** | `vexp/`: ladders, runner, scorers, stats, checks, CLI, workspace template | yes (this repo) | anywhere `pip install` puts it |
| **workspace** | `vexp.toml`, `benches/`, `models/`, `manifests/`, `plugins/`, `experiments/`, `AGENTS.md`, `RUNLOG.md`, `HANDOFF.md` | yes (the user's repo, private or public) | user's choice; one checkout per site |
| **storage** | `datasets/`, weights, `runs/`, `logs/` | never | user's choice, per site (laptop dir, GPU server, shared lab disk) |

The framework evolves for everyone; the workspace is one research project; storage is wherever the
bytes already are. Nothing in the framework knows a host name or a path.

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
```

- Current site: `$VEXP_SITE`, else `defaults.site`.
- Workspace root: `$VEXP_WORKSPACE`, else the nearest `vexp.toml` upwards.
- `vexp --on gpu <verb> ...` runs `cd <workspace> && VEXP_SITE=gpu vibe-experiment <verb> ...` on that host
  over ssh (BatchMode, all forwarding disabled, arguments quoted, an allow-list of verbs).
  `--detach` starts it in tmux with a log under `<storage>/logs/`; `vexp --on gpu wait <session>`
  blocks until it ends (exit 3 = still running).
- Small results travel through the workspace's git (manifests, RUNLOG) or `vexp fetch gpu <run>`
  (copies `run.json` and `predictions.jsonl`).

**Safety contract**: vibe-experiment writes only to the current site's workspace and storage
(`Workspace.write_roots()`, printed by `vexp doctor`). The agent rule block in `AGENTS.md` turns
this into a rule agents follow for everything else they do.

## Core objects

| Object | Defined in | Identity |
|---|---|---|
| **Bench** | `benches/<name>.toml`: data path, keys, scorer, protocols, source | hash of the spec |
| **Ladder / manifest** | `manifests/<bench>/<split>.jsonl` + `report.json` + `SHA256SUMS` | sha256 of the split file |
| **Protocol** | `[protocols.<name>]` in a bench spec: prompt, optional system prompt, optional `transform` plugin | part of the run id |
| **Model** | `models/<name>.toml`: kind + settings | hash of output-changing settings only |
| **Run** | `<storage>/runs/<run_id>/` | `<bench>-<protocol>-<model>-<split>-<hash>` |
| **Experiment** | `experiments/EXP-*.md`: hypothesis, runs, paired comparison, conclusion | file in git |

The run hash covers the bench spec, protocol, model identity, manifest checksum and scorer, and
nothing that does not change outputs (concurrency, timeouts). Changing any of the former gives a new
run directory; re-running the same command resumes the old one.

## Run lifecycle

```
vexp run -b B -m M -s S [-p P]
  ├─ load spec, manifest, model; compute run id
  ├─ skip samples already scored; retry previous infrastructure errors
  ├─ reuse model outputs: same model identity + same input (prompt, images, system) in any earlier
  │  run → copy the output, re-score it with the current scorer, mark `reused_from`
  │  (climbing a rung runs only new samples; a scorer change costs no model calls)
  ├─ for each sample (thread pool): render prompt (protocol) → model → scorer → append record
  ├─ compact predictions.jsonl (one record per sample, manifest order); write run.json with metrics
  └─ run the registered checks → PASS / WARN / FAIL
```

Infrastructure errors (timeouts, server down) are recorded with status `error`, never scored, retried
on the next run of the same command, and counted (`n_error`) in every table.

## Extension points (`plugins/*.py` in the workspace)

| Decorator | Signature | Use |
|---|---|---|
| `@register_scorer(name)` | `(response, sample, bench_spec) -> {parsed, parse_status, correct}` | official parsers, judges |
| `@register_protocol(name)` | `(sample, prompt, protocol_spec) -> (prompt, extra_inputs)` | input conditions: crops, masks, hints, image lists |
| `@register_model_kind(name)` | `(model_spec) -> callable(prompt, extra) -> {text, ...}` | local checkpoints, agent harnesses, tool loops |

Plugins are the workspace's own code. Keep unpublished methods there; the framework never needs to
know them.

## Checks

`vexp/checks.py` registers rules with `@run_check` / `@ws_check`; each returns PASS / WARN / FAIL with
the flagged samples. Thresholds live in `[checks]` of `vexp.toml`.

| Run checks | Workspace checks (`doctor`) |
|---|---|
| coverage, unparsed rate, truncation, answer bias, manifest unchanged | sites and write roots, benches + data + manifests, models, credentials, agent rule version |

## Design rules for contributors

1. Standard library only in the core.
2. Every routine operation is a verb with a section in `docs/COMMANDS.md` (enforced by a test).
3. Every comparison or check prints a verdict; no raw id dumps for people to compare.
4. No path, host or user name in the framework or its templates (enforced by a test).
5. Anything ported from an external method cites its source (repo, file, commit) in the docstring.
