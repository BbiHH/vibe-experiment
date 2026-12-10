"""`vexp` command line. One verb per routine operation; every verb is documented in
docs/COMMANDS.md (tests/test_commands_doc.py enforces a section per verb).

Add `--on <site>` before the verb to run it in the workspace checkout on that site over ssh.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, analysis, benches, checks, config, manifests, models, records, remote, runner, scaffold, stats
from .io import read_json
from .registry import load_plugins


def _ws(args):
    ws = config.load()
    load_plugins(ws.root)
    return ws


def _csv(s: str) -> list[str]:
    return [x for x in s.split(",") if x]


# ------------------------------------------------------------------ verbs

def cmd_init(a):
    files = scaffold.init(Path(a.dir), a.project, a.example, a.storage)
    print(f"created workspace {a.dir}:")
    for f in files:
        print(f"  {f}")
    nxt = "vexp freeze toy && vexp run -b toy -m mock-a,mock-b -s quick && vexp compare mock-a-quick mock-b-quick" if a.example \
        else "vexp new-bench <name>  (then edit benches/<name>.toml and put the data under storage)"
    print(f"\nnext:  cd {a.dir} && vexp doctor\n       {nxt}")
    print("agent: vexp skill --install   (then ask Claude Code, Codex or Gemini CLI in plain words)")


def cmd_doctor(a):
    ws = _ws(a)
    f = checks.check_workspace(ws)
    print(f"workspace {ws.root}  (project {ws.name}, site {ws.site.name})")
    print(checks.render(f))
    return 1 if checks.worst(f) == "FAIL" else 0


def cmd_list(a):
    ws = _ws(a)
    print("benches:")
    for b in benches.bench_names(ws):
        try:
            spec = benches.load_spec(ws, b)
            sp = manifests.splits_of(ws, b)
            print(f"  {b:<20} protocols: {', '.join(benches.protocol_names(spec))}   splits: {', '.join(sp) or '(not frozen)'}")
        except SystemExit as e:
            print(f"  {b:<20} ERROR {e}")
    print("models:")
    for m in models.model_names(ws):
        try:
            s = models.load_spec(ws, m)
            print(f"  {m:<20} kind={s['kind']} {s.get('model', '')}")
        except SystemExit as e:
            print(f"  {m:<20} ERROR {e}")
    names = [n + ("*" if n == ws.site.name else "") for n in ws.sites()]
    print("sites: " + ", ".join(names) + "   (* = current)")


def cmd_freeze(a):
    ws = _ws(a)
    for b in _csv(a.bench):
        rep = manifests.freeze(ws, b, force=a.force, seed=a.seed)
        print(f"froze {b}: {rep['algorithm']} seed={rep['seed']} pool={rep['pool']}")
        for s, v in rep["splits"].items():
            short = f"  (short by {v['shortfall']})" if v["shortfall"] else ""
            print(f"  {s:<11} {v['actual']:>6}{short}   {json.dumps(v['by_stratum'])[:100]}")
    print("commit manifests/ to the workspace repo: they define what every later run is compared on.")


def cmd_budgets(a):
    ws = _ws(a)
    k = stats.min_significant_flips()
    print("| split | n | accuracy 95% CI half-width (at 50%) | smallest paired Δ that can reach p<0.05* |")
    print("|---|---|---|---|")
    for name, n in [*sorted(ws.budgets.items(), key=lambda kv: kv[1]), ("holdout", ws.holdout)]:
        floor = f"{100 * k / n:.1f} pts" if n >= k else "none (too few samples)"
        print(f"| {name} | {n} | ±{100 * stats.halfwidth(n):.1f} pts | {floor} |")
    print(f"\n*exact McNemar: with every flip in one direction, {k} flips are the minimum for p<0.05, so a "
          f"split of n samples cannot show a paired difference smaller than {k}/n; real flips go both ways, so "
          "the usable threshold is higher.\nLadder: smoke = does it run, quick = is something clearly broken, "
          "standard/validation = smaller effects, holdout once to confirm, the full official bench for reported numbers.")


def cmd_run(a):
    ws = _ws(a)
    rc = 0
    for b in _csv(a.bench):
        spec = benches.load_spec(ws, b)
        protos = _csv(a.protocol) if a.protocol else [benches.default_protocol(spec)]
        for p in protos:
            for m in _csv(a.model):
                for s in _csv(a.split):
                    out = runner.run(ws, b, m, s, p, a.concurrency)
                    f = checks.check_run(ws, out)
                    print(checks.render(f))
                    rc = max(rc, 1 if checks.worst(f) == "FAIL" else 0)
    return rc


def _filter_runs(ws, a):
    rs = analysis.all_runs(ws)
    for key in ("bench", "model", "split", "protocol"):
        v = getattr(a, key, None)
        if v:
            rs = [r for r in rs if r[key] in _csv(v)]
    return rs


def cmd_runs(a):
    ws = _ws(a)
    for r in _filter_runs(ws, a):
        print(f"{r['run_id']:<70} {analysis.fmt_acc(r['metrics']):>12}  {r['finished']}")


def cmd_table(a):
    ws = _ws(a)
    print(analysis.table(_filter_runs(ws, a), by_stratum=a.by_stratum))


def cmd_show(a):
    ws = _ws(a)
    d = analysis.resolve(ws, a.run)
    print(json.dumps(json.loads((d / "run.json").read_text()), indent=2, ensure_ascii=False))


def cmd_cases(a):
    ws = _ws(a)
    d = analysis.resolve(ws, a.run)
    rows = analysis.cases(d, a.which, a.stratum, a.limit)
    for p in rows:
        resp = (p.get("response") or p.get("error") or "").strip().replace("\n", " ⏎ ")
        print(f"- {p['sample_id']} [{p.get('stratum')}] gold={p.get('gold')!r} parsed={p.get('parsed')!r}\n    {resp[:a.width]}")
    print(f"({len(rows)} shown, {a.which})")


def cmd_compare(a):
    ws = _ws(a)
    da, db = analysis.resolve(ws, a.a), analysis.resolve(ws, a.b)
    group_of = None
    try:  # questions sharing an image / passage are not independent: add a cluster-bootstrap CI
        spec = benches.load_spec(ws, read_json(da / "run.json")["bench"])
        if spec.get("group_key"):
            group_of = {s["sample_id"]: s.get(spec["group_key"]) for s in benches.load_samples(ws, spec)}
    except Exception:  # bench spec or data not on this site: plain McNemar only
        group_of = None
    c = analysis.compare(da, db, group_of)
    if a.json:
        print(json.dumps(c, indent=2))
    else:
        print(analysis.compare_text(c, a.show))


def cmd_check(a):
    ws = _ws(a)
    rc = 0
    for ref in a.runs:
        d = analysis.resolve(ws, ref)
        f = checks.check_run(ws, d)
        print(f"# {d.name}")
        print(checks.render(f))
        rc = max(rc, 1 if checks.worst(f) == "FAIL" else 0)
    return rc


def _commit(ws) -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ws.root, capture_output=True, text=True)
        return out.stdout.strip() or "?"
    except OSError:
        return "?"


def cmd_card(a):
    ws = _ws(a)
    path, result = records.card(ws, a.title, a.runs, commit=_commit(ws), who=a.who)
    print(f"wrote {path}\nresult: {result}\nindexed in {path.parent / 'INDEX.md'}; fill in Hypothesis and Conclusion")


def cmd_log(a):
    """Draft a RUNLOG.md entry for the given runs (printed; paste or --append)."""
    ws = _ws(a)
    lines = [f"## {dt.date.today().isoformat()} — {a.title or 'runs'} (by {a.who})", "",
             f"- site: {ws.site.name}; workspace commit: {_commit(ws)}; vexp {__version__}"]
    for ref in a.runs:
        d = analysis.resolve(ws, ref)
        r = json.loads((d / "run.json").read_text())
        f = checks.check_run(ws, d)
        lines.append(f"- `{r['run_id']}`: acc {analysis.fmt_acc(r['metrics'])} "
                     f"({r['metrics']['n_scored']}/{r['metrics']['n_total']}), checks {checks.worst(f)}")
    lines += ["- command: `" + (a.command or "vexp run ...") + "`", "- surprising: ", "- uncertain: ", ""]
    text = "\n".join(lines)
    if a.append:
        with open(ws.path("RUNLOG.md"), "a") as fh:
            fh.write("\n" + text)
        print(f"appended to {ws.path('RUNLOG.md')}")
    else:
        print(text)


def cmd_new_bench(a):
    ws = _ws(a)
    if a.source:
        from . import hub
        imp = hub.import_split(ws.site.storage, a.name, a.source, a.config, a.split, a.sample, token_env=a.token_env)
        path = scaffold.bench_from_import(ws.root, a.name, imp)
        g = imp["guess"]
        print(f"imported {imp['rows']} rows ({imp['images']} images) to {imp['data_path']}")
        print(f"wrote {path} with guesses: " + ", ".join(f"{k}={v}" for k, v in g.items() if v))
        print(f"confirm the keys, prompts and scorer (they change results), then `vexp freeze {a.name}`")
        return 0
    print(f"wrote {scaffold.new_bench(ws.root, a.name)}; fill it in, put the data under storage, then `vexp freeze {a.name}`")


def cmd_new_model(a):
    ws = _ws(a)
    print(f"wrote {scaffold.new_model(ws.root, a.name)}")


def cmd_rules(a):
    print(scaffold.core_rules())


def cmd_skill(a):
    if not a.install:
        print(scaffold.skill_text(), end="")
        return 0
    for path, status in scaffold.install_skill(Path(a.dir), _csv(a.agents)):
        print(f"{status:<10} {path}")
    print("restart your agent session to load it; then just ask, e.g. \"is my new checkpoint better on <bench>?\"")


def cmd_wait(a):
    """Block until a tmux session (started by --detach) ends; exit 3 if still running after --max-wait."""
    t0 = time.time()
    while subprocess.call(["tmux", "has-session", "-t", a.session], stderr=subprocess.DEVNULL) == 0:
        if time.time() - t0 > a.max_wait:
            print(f"{a.session} still running after {a.max_wait}s; call again")
            return 3
        time.sleep(min(30, a.max_wait))
    print(f"{a.session} finished")
    return 0


def cmd_fetch(a):
    ws = _ws(a)
    for d in remote.fetch(ws, a.site, a.runs):
        print(f"fetched {d}")


# ------------------------------------------------------------------ parser

def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="vexp", description="Quick, reusable LLM and MLLM experiments for you and your coding agent. Docs: docs/COMMANDS.md")
    ap.add_argument("--version", action="version", version=f"vexp {__version__}")
    ap.add_argument("--on", metavar="SITE", help="run the verb in the workspace on SITE over ssh")
    ap.add_argument("--detach", action="store_true", help="with --on: start in tmux with a log, return at once")
    sub = ap.add_subparsers(dest="verb", required=True)

    def add(name, fn, help_):
        p = sub.add_parser(name, help=help_, description=help_.replace("%%", "%"))
        p.set_defaults(fn=fn)
        return p

    p = add("init", cmd_init, "create a workspace from the template")
    p.add_argument("dir")
    p.add_argument("--project")
    p.add_argument("--storage", help="storage path for the local site (default ./storage, gitignored)")
    p.add_argument("--example", action="store_true", help="add a toy bench, two mock models and toy data")
    add("doctor", cmd_doctor, "check the workspace: sites, benches, manifests, models, credentials, agent rules")
    add("list", cmd_list, "list benches (protocols, frozen splits), models and sites")
    p = add("freeze", cmd_freeze, "build and freeze the sample ladder of one or more benches")
    p.add_argument("bench", help="bench name(s), comma-separated")
    p.add_argument("--force", action="store_true")
    p.add_argument("--seed", type=int)
    add("budgets", cmd_budgets, "what difference each ladder rung can see (CI half-widths)")
    p = add("run", cmd_run, "run bench x protocol x model x split (comma lists), resumable, then check")
    p.add_argument("-b", "--bench", required=True)
    p.add_argument("-m", "--model", required=True)
    p.add_argument("-s", "--split", default="quick")
    p.add_argument("-p", "--protocol", help="default: the bench's default_protocol")
    p.add_argument("-j", "--concurrency", type=int)
    for name, fn, h in (("runs", cmd_runs, "list runs"), ("table", cmd_table, "results table with 95%% CIs")):
        p = add(name, fn, h)
        for k in ("bench", "model", "split", "protocol"):
            p.add_argument(f"--{k}")
        if name == "table":
            p.add_argument("--by-stratum", action="store_true")
    p = add("show", cmd_show, "print one run's run.json")
    p.add_argument("run")
    p = add("cases", cmd_cases, "show wrong / unparsed / error / right samples of a run")
    p.add_argument("run")
    p.add_argument("which", nargs="?", default="wrong", choices=["wrong", "unparsed", "error", "right"])
    p.add_argument("--stratum")
    p.add_argument("-n", "--limit", type=int, default=20)
    p.add_argument("--width", type=int, default=240)
    p = add("compare", cmd_compare, "paired comparison of two runs on the same samples (flips + exact McNemar)")
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("--show", type=int, default=10)
    p.add_argument("--json", action="store_true")
    p = add("check", cmd_check, "registered run checks (PASS / WARN / FAIL)")
    p.add_argument("runs", nargs="+")
    p = add("log", cmd_log, "draft a RUNLOG.md entry for runs")
    p.add_argument("runs", nargs="+")
    p.add_argument("--title")
    p.add_argument("--who", default="agent")
    p.add_argument("--command")
    p.add_argument("--append", action="store_true")
    p = add("card", cmd_card, "write an experiment card (runs, paired verdicts, per-stratum deltas) and index it")
    p.add_argument("title", help="the question, e.g. \"Is the new checkpoint better?\"")
    p.add_argument("runs", nargs="+", help="run refs; the first is the control")
    p.add_argument("--who", default="agent")
    p = add("new-bench", cmd_new_bench, "write a bench spec stub, or import a Hugging Face dataset with --from hf:<org>/<dataset>")
    p.add_argument("name")
    p.add_argument("--from", dest="source", metavar="hf:ORG/DATASET", help="import rows (and images) from the Hugging Face dataset viewer")
    p.add_argument("--config", help="dataset config (default: 'default' or the only one)")
    p.add_argument("--split", help="dataset split (default: test, validation, dev, ...)")
    p.add_argument("--sample", type=int, help="keep a seeded random subset of N rows (bounds image downloads)")
    p.add_argument("--token-env", default="HF_TOKEN", help="NAME of the env var with a token for gated datasets")
    p = add("new-model", cmd_new_model, "write a model spec stub")
    p.add_argument("name")
    add("rules", cmd_rules, "print the current core agent-rules block for AGENTS.md")
    p = add("skill", cmd_skill, "print the agent skill (SKILL.md); --install copies it where Claude Code, Codex and Gemini CLI find it")
    p.add_argument("--install", action="store_true")
    p.add_argument("--agents", default="claude,codex,gemini", help="comma list of claude, codex, gemini")
    p.add_argument("--dir", default="~", help="install root: ~ for every project (default), . for this project only")
    p = add("wait", cmd_wait, "wait for a detached tmux session to end (exit 3 = still running)")
    p.add_argument("session")
    p.add_argument("--max-wait", type=int, default=540)
    p = add("fetch", cmd_fetch, "copy named runs (run.json, predictions.jsonl) from a site to local storage")
    p.add_argument("site")
    p.add_argument("runs", nargs="+")
    return ap


VERBS = ["init", "doctor", "list", "freeze", "budgets", "run", "runs", "table", "show", "cases", "compare",
         "check", "log", "card", "new-bench", "new-model", "rules", "skill", "wait", "fetch"]


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = parser()
    a = ap.parse_args(argv)
    try:
        if a.on:
            ws = config.load()
            i = argv.index(a.verb)
            cmd = remote.build(ws, a.on, argv[i:], detach=a.detach)
            return remote.execute(cmd)
        return a.fn(a) or 0
    except config.ConfigError as e:
        print(f"vexp: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
