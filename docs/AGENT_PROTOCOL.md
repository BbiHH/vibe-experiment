# Agent protocol: how a researcher and their agents share the work

vibe-experiment was developed in a setup where coding agents (Claude Code, Codex, Gemini CLI) do most of the
running, checking and record keeping, and one researcher makes the decisions. This document is the
protocol that made that work. `vexp init` writes its core rules into the workspace's `AGENTS.md`
(between `<!-- vexp:core-rules vN -->` markers); `vexp rules` prints the current version.

## 1. Principles

1. **Agents execute, the researcher decides.** Anything that changes a result is the researcher's
   call; everything else agents do without asking, and record.
2. **Rules, not trust.** What agents may do is written down (files, config, checks), not implied.
3. **Rules, not eyeballing.** Every comparison is a command with a verdict. If one is missing, an
   agent adds a verb or a check, never a one-off script whose output a person must read line by line.
4. **Everything leaves a trace.** Append-only logs make a multi-agent workspace auditable.
5. **Frame before running.** A request that is only an idea is turned into a question, a paired
   comparison, a bench and a decision rule, shown to the researcher before anything runs.
6. **Framework and workspace stay apart.** The workspace holds the project (configs, plugins,
   records); the installed framework is read-only. Improvements every project would want go back to
   the framework as a proposal, not as a patch inside one workspace.

## 2. Decision rights

| The researcher decides | Agents decide (and log in RUNLOG.md) |
|---|---|
| data, sample sizes, which benchmarks | file layout, sharding, retries |
| systems and conditions compared | concurrency, replicas, which idle GPU |
| prompts and protocols, decoding settings | resuming, re-running after infrastructure errors |
| metrics, scorers, exclusions | wording of reports |
| compute budget, gate reviews | |

Before a new setting takes effect, the agent states its key values, the defaults it filled in, and
any risk or inconsistency (`vexp confirm ... --show` prints them), and waits for a yes. **This is
enforced**: `vexp run` refuses splits above `smoke` until every bench x protocol and model it uses is
confirmed. In `[confirm] mode = "record"` the agent records the yes with the researcher's own words
(`vexp confirm ... --said "..."`, kept in `confirmed.toml` and `DECISIONS.md`); in `tty` mode only
the researcher can confirm, at a terminal. Changing a confirmed setting voids its confirmation.
Running already-confirmed work never waits.

**Routine runs need no plan and no permission**: an existing bench and protocol, a registered model,
splits up to `standard`. Ask first for a new bench or protocol, a new model's settings, and runs on
`validation`, `holdout` or the full benchmark that are meant as results.

Agents do not propose extra runs because a job finished; new runs follow from what the analysis
found.

## 3. Safety

- Write only inside the current site's workspace and storage (`vexp doctor` prints them).
- Reach other machines only as configured sites (`vexp --on <site>`): no other hosts, no port or
  agent forwarding, no ad-hoc file copies.
- Never read, print or commit credentials. Model specs name an environment variable.
- Heavy compute only on `compute` sites, within the site's `gpu_limit`, without disturbing other
  users of shared machines. Long jobs run detached in tmux with a log.

## 4. Method rules agents enforce

- Freeze before looking; never edit manifests; never re-freeze without the researcher's yes.
- Tune on the baseline / control only; never tune to make an effect appear.
- Iterate on `quick` / `standard`, confirm once on `holdout`, report from the full benchmark.
- Compare paired, on the same samples; read flips and the verdict.
- Cite the source of anything copied (repo, file, commit, paper section).
- Infrastructure failures: recorded, retried on resume, never scored, always counted.

## 5. Records

| File | Rule | Content |
|---|---|---|
| `RUNLOG.md` | append-only | date, who, exact command, workspace commit, outcome, surprises, uncertainties (`vexp log` drafts it) |
| `HANDOFF.md` | append-only | one line per work session: what was done or is needed, files touched, next owner |
| `experiments/EXP-*.md` | one per hypothesis | hypothesis and decision rule written before the runs; runs; paired comparison; conclusion |
| `DECISIONS.md` | append-only, written by `vexp confirm` / `vexp gate` | what the researcher confirmed, when, in their words |
| `benches/<name>.md` | generated part + researcher's part | the bench's evaluation manual (`vexp manual`) |

Start of every work session: read `AGENTS.md`, `DECISIONS.md`, the last 20 RUNLOG entries and HANDOFF.md.

## 6. Several agents in one workspace

Give each agent a role and a set of files it owns (the project section of `AGENTS.md` has a table
for this). Example that worked well:

| Agent | Role | Owns |
|---|---|---|
| Claude | coordination, experiment design | `benches/`, protocols, `experiments/`, `AGENTS.md` |
| Codex | execution on servers, code, independent review | `plugins/`, server operations, review notes |
| Gemini | analysis and figures | `analysis/` |

Anything outside an agent's own files is requested in `HANDOFF.md`. Conclusions are re-checked by a
different agent from the one that produced them.

Git on a shared checkout: new commits only (no amend, rebase, reset, force-push), stage by path,
commit only your own files, leave other agents' uncommitted work alone.

## 7. Gates

For a new project, stop for the researcher's review at three points:

1. **Setup**: environment, data sources and versions chosen.
2. **Data**: ladder frozen; preprocessing checked; a few samples per stratum read by a person.
3. **Calibration**: smoke and quick runs of the baseline read by a person (raw outputs, parse
   failures) before any treatment is compared.

After that, routine diagnosis runs freely under the rules above. To make the gates part of the
workspace, list the phases in `vexp.toml` (`[phases] order = [...]`, `results_from = "..."`):
`vexp gate` shows where the project is, results-grade runs wait for the `results_from` phase, and
`vexp gate pass` (the researcher's call, recorded like a confirmation) moves to the next phase.

## 8. Project rules

How runs are done in one project (decoding defaults, the baseline, which split decides, budget limits,
what counts as a result, sites, roles, language) is written in the **Project rules** section of the
workspace's `AGENTS.md`, and only there, so every agent and every site follows the same lines. When
the researcher states a lasting rule, the agent shows the exact bullet, writes it on a yes and commits
it; a project rule may tighten the core rules, never loosen them. `vexp rules --update` refreshes the
core block without touching this section.

## 9. Language

Many researchers want reports in their own language and code in English. Write that in the project
section of `AGENTS.md`, e.g. "Reports to me in Chinese; code, configs, RUNLOG and commit messages in
English."
