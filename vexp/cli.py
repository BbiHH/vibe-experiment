"""`vexp` command line. One verb per routine operation; every verb is documented in
docs/COMMANDS.md (tests/test_commands_doc.py enforces a section per verb).

Add `--on <site>` before the verb to run it in the workspace checkout on that site over ssh.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, analysis, assets, benches, checks, config, confirm, index, jobqueue, ladder, manifests, manual, models, records, remote, runner, scaffold, stats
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
    files = scaffold.init(Path(a.dir), a.project, a.example, a.storage, dry_run=a.dry_run)
    if a.dry_run:
        print(f"dry run: nothing written. `vexp init {a.dir}` would do this (existing files are kept):")
        for f in files:
            print(f"  {f}")
        return
    print(f"workspace ready in {a.dir} (existing files are kept, never overwritten):")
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
        if a.extend:
            rep = manifests.extend(ws, b)
            print(f"extended {b}: {rep['parent']['version']} -> {rep['version']} ({rep['kept_from_parent']} samples kept "
                  f"as the prefix, {rep['drawn']} drawn from the rest; holdout unchanged)")
        elif a.adopt:
            rep = manifests.adopt(ws, b, force=a.force)
            print(f"adopted {b}: existing splits in {rep['adopted_from']} (nesting checked, SHA256SUMS written)")
        else:
            rep = manifests.freeze(ws, b, force=a.force, seed=a.seed)
            print(f"froze {b}: {rep['algorithm']} seed={rep['seed']} pool={rep['pool']}")
        names = {r["name"]: ladder.label(r) for r in rep.get("rungs", [])}
        for s, v in rep["splits"].items():
            short = f"  (short by {v['shortfall']})" if v["shortfall"] else ""
            s = names.get(s, s)
            strata = "" if list(v["by_stratum"]) in (["None"], []) else json.dumps(v["by_stratum"])[:100]
            print(f"  {s:<18} {v['actual']:>6}{short}   {strata}")
        sp = rep["splits"]
        if "holdout" in sp and sp["holdout"]["actual"] == 0:
            print("WARN  holdout is empty: the data is too small for a held-out confirmation; "
                  "lower `holdout` or the budgets in the bench spec")
        same = [s for s, v in sp.items() if s not in ("holdout", "full") and v["actual"] == sp.get("full", {}).get("actual")]
        if len(same) > 1:
            print(f"WARN  {', '.join(same)} are all the whole pool: climbing these rungs adds no samples")
    print("commit manifests/ to the workspace repo: they define what every later run is compared on.")


def cmd_budgets(a):
    ws = _ws(a)
    k = stats.min_significant_flips()
    print("| split | n | accuracy 95% CI half-width (at 50%) | smallest paired Δ that can reach p<0.05* |")
    print("|---|---|---|---|")
    rungs = [(r["name"] + (f" ({r['alias']})" if r["alias"] and r["alias"] != r["name"] else ""), r["requested"])
             for r in ladder.plan(ladder.raw_budgets(ws))]
    for name, n in [*rungs, ("holdout", ws.holdout)]:
        floor = f"{100 * k / n:.1f} pts" if n >= k else "none (too few samples)"
        print(f"| {name} | {n} | ±{100 * stats.halfwidth(n):.1f} pts | {floor} |")
    print(f"\n*exact McNemar: with every flip in one direction, {k} flips are the minimum for p<0.05, so a "
          f"split of n samples cannot show a paired difference smaller than {k}/n; real flips go both ways, so "
          "the usable threshold is higher.\nLadder: smoke = does it run, quick = is something clearly broken, "
          "standard/validation = smaller effects, holdout once to confirm, the full official bench for reported numbers.")


def _combos(ws, a):
    for b in _csv(a.bench):
        spec = benches.load_spec(ws, b)
        protos = _csv(a.protocol) if a.protocol else [benches.default_protocol(spec)]
        for p in protos:
            for m in _csv(a.model):
                for s in _csv(a.split):
                    yield b, p, m, ladder.resolve(ws, b, s)  # aliases -> the bench's rung names


def _apply_plan(ws, a):
    if not a.plan:
        if not (a.bench and a.model):
            raise config.ConfigError("vexp run needs -b and -m (or --plan NAME)")
        return
    plans = ws.data.get("plans", {})
    if a.plan not in plans:
        raise config.ConfigError(f"no [plans.{a.plan}] in vexp.toml (have: {', '.join(plans) or 'none'})")
    pl = plans[a.plan]
    j = lambda v: ",".join(v) if isinstance(v, list) else v
    a.bench = a.bench or j(pl.get("bench"))
    a.model = a.model or j(pl.get("model"))
    a.protocol = a.protocol or j(pl.get("protocol"))
    a.split = a.split or j(pl.get("split")) or "quick"
    if not (a.bench and a.model):
        raise config.ConfigError(f"[plans.{a.plan}] needs bench and model")


def cmd_run(a):
    ws = _ws(a)
    _apply_plan(ws, a)
    a.split = a.split or "quick"
    rc = 0
    combos = list(_combos(ws, a))
    if a.dry_run:
        print("| run | samples | done | reusable | model calls | not confirmed |\n|---|---|---|---|---|---|")
        total = 0
        for b, p, m, s in combos:
            pl = runner.plan(ws, b, m, s, p)
            total += pl["model_calls"]
            print(f"| {pl['run_id']} | {pl['n']} | {pl['done']} | {pl['reusable']} | {pl['model_calls']} | "
                  f"{', '.join(pl['unconfirmed']) or '-'} |")
        print(f"\n{len(combos)} run(s), {total} model call(s); nothing was run (--dry-run)")
        return 0
    for b, p, m, s in combos:
        confirm.require(ws, b, p, m, s)  # check every combination before starting any
        confirm.require_phase(ws, s, b)
    for b, p, m, s in combos:
        out = runner.run(ws, b, m, s, p, a.concurrency)
        f = checks.check_run(ws, out)
        print(checks.render(f))
        rc = max(rc, 1 if checks.worst(f) == "FAIL" else 0)
    return rc


def _filter_runs(ws, a, rs=None):
    rs = analysis.all_runs(ws) if rs is None else rs
    for key in ("bench", "model", "split", "protocol"):
        v = getattr(a, key, None)
        if v:
            want = set(_csv(v))
            if key == "split":  # a rung name, its alias, or `all` for capped rungs
                rs = [r for r in rs if want & {r["split"], r.get("split_alias"), "all" if r.get("split_capped") else None}]
            else:
                rs = [r for r in rs if r[key] in want]
    return rs


def cmd_runs(a):
    ws = _ws(a)
    for r in _filter_runs(ws, a):
        print(f"{r['run_id']:<70} {analysis.fmt_acc(r['metrics']):>12}  {r['finished']}")


def cmd_table(a):
    ws = _ws(a)
    with index.opened(ws) as (con, res):
        rs = _filter_runs(ws, a, index.records(con))
    _index_skipped(res)
    means = _csv(a.metrics) if a.metrics is not None else list(ws.data.get("table", {}).get("metrics", []))
    shown = rs if a.all else [r for r in rs if not r["_superseded"]]
    print(analysis.table(shown, by_stratum=a.by_stratum, means=means))
    if len(shown) < len(rs):
        print(f"\n{len(rs) - len(shown)} older run(s) of the same bench / protocol / model / split not shown (--all shows them)")


def _index_skipped(res):
    for rid, why in res["skipped"]:
        print(f"vexp: not indexed: {rid} ({why})", file=sys.stderr)


def cmd_index(a):
    ws = _ws(a)
    if a.schema:
        print(index.SCHEMA.strip())
        return
    with index.opened(ws, rebuild=a.rebuild) as (con, res):
        n, old, preds = con.execute("SELECT COUNT(*), COALESCE(SUM(superseded), 0), (SELECT COUNT(*) FROM predictions) FROM runs").fetchone()
    _index_skipped(res)
    print(f"{index.path(ws)}: {n} runs ({old} superseded), {preds} predictions\n"
          f"read {res['read']}, unchanged {res['unchanged']}, dropped {res['dropped']}, not indexed {len(res['skipped'])}")
    return 1 if res["skipped"] else 0


def cmd_query(a):
    ws = _ws(a)
    with index.opened(ws) as (con, res):
        cols, rows = index.query(con, a.sql)
    _index_skipped(res)
    if a.format == "json":
        print(json.dumps([dict(zip(cols, r)) for r in rows], ensure_ascii=False, indent=2))
    elif a.format == "csv":
        w = csv.writer(sys.stdout, lineterminator="\n")
        w.writerows([cols, *rows])
    else:
        print(analysis.grid(cols, rows[:a.limit] if a.limit else rows))
        if a.limit and len(rows) > a.limit:
            print(f"\n({a.limit} of {len(rows)} rows; -n 0 shows all)")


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
        lines.append(f"- `{r['run_id']}` ({r.get('split_label') or r['split']}"
                     + (f", manifest {r['manifest_version']}" if r.get("manifest_version") else "") + f"): "
                     f"acc {analysis.fmt_acc(r['metrics'])} "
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
        import tomllib
        written = tomllib.loads(path.read_text())
        g = {**imp["guess"], "scorer": written.get("scorer")}
        ref = written.get("method", {}).get("reference")
        print(f"imported {imp['rows']} rows ({imp['images']} images) to {imp['data_path']}")
        print(f"wrote {path} with guesses: " + ", ".join(f"{k}={v}" for k, v in g.items() if v)
              + (f" (official parser, [method] reference = {ref})" if ref else ""))
        print(f"next: `vexp preview {a.name}`, then show the user `vexp confirm -b {a.name} --show` "
              f"(keys, prompts and scorer change results), then `vexp freeze {a.name}`")
        return 0
    print(f"wrote {scaffold.new_bench(ws.root, a.name)}; fill it in, put the data under storage, then `vexp freeze {a.name}`")


def cmd_new_model(a):
    ws = _ws(a)
    print(f"wrote {scaffold.new_model(ws.root, a.name)}")


def cmd_preview(a):
    ws = _ws(a)
    p = manual.preview(ws, a.bench, a.protocol, a.n)
    print(manual.preview_text(p, a.width))
    return 1 if "FAIL" in (p["render"]["level"], p["scorer_check"]["level"]) else 0


def cmd_manual(a):
    ws = _ws(a)
    for b in _csv(a.bench) if a.bench else benches.bench_names(ws):
        print(f"wrote {manual.write(ws, b)}")


def cmd_confirm(a):
    ws = _ws(a)
    if a.list:
        es = confirm.entries(ws)
        print(f"confirmation mode: {confirm.mode(ws)}; {len(es)} confirmation(s) in {confirm.FILE}")
        cur = {}
        for b in benches.bench_names(ws):
            spec = benches.load_spec(ws, b)
            for p in benches.protocol_names(spec):
                cur[("bench", b, p)] = confirm.bench_fingerprint(ws, spec, p)
        for m in models.model_names(ws):
            cur[("model", m, None)] = confirm.model_fingerprint(models.load_spec(ws, m))
        for (k, n, p), fp in cur.items():
            st = "confirmed" if confirm.is_confirmed(ws, k, n, fp, p) else (
                "CHANGED since confirmed" if any(e.get("kind") == k and e.get("name") == n and e.get("protocol") == p
                                                  for e in confirm.entries(ws)) else "not confirmed")
            print(f"  {k:<6} {n + (' / ' + p if p else ''):<40} {st}")
        return 0
    if not (a.bench or a.model):
        raise config.ConfigError("name what to confirm: -b BENCH [-p PROTOCOLS] and/or -m MODELS (or --list)")
    objs = []
    for b in _csv(a.bench or ""):
        spec = benches.load_spec(ws, b)
        for p in (_csv(a.protocol) if a.protocol else benches.protocol_names(spec)):
            objs.append(("bench", b, p, confirm.bench_fingerprint(ws, spec, p), confirm.describe_bench(ws, b, p)))
    for m in _csv(a.model or ""):
        objs.append(("model", m, None, confirm.model_fingerprint(models.load_spec(ws, m)), confirm.describe_model(ws, m)))
    lines = []
    for k, n, p, fp, desc in objs:
        state = "already confirmed" if confirm.is_confirmed(ws, k, n, fp, p) else "NOT confirmed"
        lines += desc + [f"  status        {state} (fingerprint {fp})", ""]
    mode = confirm.mode(ws)
    if a.show or mode == "off":
        print("\n".join(lines).rstrip())
        if mode == "off":
            print("\n[confirm] mode = off in vexp.toml: nothing to record")
        return 0
    if mode == "tty":
        said = confirm.ask_tty(lines)
        how = "tty"
    else:
        said = (a.said or "").strip()
        if not said:
            raise config.ConfigError("record mode needs the researcher's own words: "
                                     "show them these values (--show), then pass --said \"<what they said>\"")
        print("\n".join(lines).rstrip())
        how = "record"
    todo = [(k, n, p, fp) for k, n, p, fp, _ in objs if not confirm.is_confirmed(ws, k, n, fp, p)]
    for k, n, p, fp in todo:
        confirm.record(ws, k, n, fp, said, how, p)
    print(f"\nrecorded {len(todo)} confirmation(s) in {confirm.FILE} and DECISIONS.md"
          + (f" ({len(objs) - len(todo)} already confirmed)" if len(objs) > len(todo) else ""))


def cmd_adopt(a):
    from . import adopt
    ws = _ws(a)
    results = [adopt.check(ws, m) for m in _csv(a.model)]
    lines = [ln for r in results for ln in adopt.describe(r) + [""]]
    mode = confirm.mode(ws)
    if a.show or not any(r["ok"] for r in results):
        print("\n".join(lines).rstrip())
        if not any(r["ok"] for r in results):
            print("\nnothing to adopt")
        return 0
    if mode == "tty":
        said, how = confirm.ask_tty(lines), "tty"
    elif mode == "off":
        said, how = "", "off"
        print("\n".join(lines).rstrip())
    else:
        said = (a.said or "").strip()
        if not said:
            raise config.ConfigError("record mode needs the researcher's own words: "
                                     "show them the check (--show), then pass --said \"<what they said>\"")
        print("\n".join(lines).rstrip())
        how = "record"
    lines = [ln for r in results if (ln := adopt.record(ws, r, said, how))]
    print(f"\nadopted {sum(len(r['ok']) for r in results)} run(s) in {adopt.path(ws)}; "
          "add to DECISIONS.md in the workspace:\n" + "\n".join(lines))
    return 0


def cmd_gate(a):
    ws = _ws(a)
    ph = confirm.phases(ws)
    if ph is None:
        print("no [phases] in vexp.toml: the project has no phases (optional; see docs/COMMANDS.md#gate)")
        return 0
    marks = [f"[{p}]" if p == ph["current"] else p for p in ph["order"]]
    print("phases: " + " -> ".join(marks) + ("   (all passed)" if ph["current"] is None else ""))
    print(f"results-grade runs ({', '.join(confirm.RESULT_SPLITS)}) allowed from phase {ph['results_from']!r}: "
          + ("yes" if ph["index"] >= ph["results_index"] else "not yet"))
    if a.action != "pass":
        return 0
    if ph["current"] is None:
        raise config.ConfigError("every phase is already passed")
    lines = [f"pass phase {ph['current']!r} and start "
             + (repr(ph['order'][ph['index'] + 1]) if ph["index"] + 1 < len(ph["order"]) else "nothing (last phase)")]
    mode = confirm.mode(ws)
    if mode == "tty":
        said, how = confirm.ask_tty(lines), "tty"
    else:
        said = (a.said or "").strip()
        if mode == "record" and not said:
            raise config.ConfigError("passing a phase is the researcher's call: pass --said \"<their words>\"")
        said, how = said or "(confirmation off)", mode
    confirm.record(ws, "gate", ph["current"], "phase", said, how)
    print(f"passed {ph['current']!r}; recorded in {confirm.FILE} and DECISIONS.md")


def cmd_prepare(a):
    ws = _ws(a)
    from .registry import PREPARERS
    from .io import write_json
    spec = benches.load_spec(ws, a.bench)
    name = spec.get("prepare")
    if not name:
        raise config.ConfigError(f"benches/{a.bench}.toml has no `prepare = \"<step>\"` (a @register_prepare plugin)")
    if name not in PREPARERS:
        raise config.ConfigError(f"prepare step {name!r} not registered (add it in plugins/; have: {', '.join(sorted(PREPARERS)) or 'none'})")
    info = PREPARERS[name](ws, spec, dict(spec.get("prepare_args", {}))) or {}
    rows = len(benches.load_samples(ws, spec))
    rec = {"bench": a.bench, "step": name, "args": spec.get("prepare_args", {}), "source": spec.get("source", {}),
           "rows": rows, "site": ws.site.name, "when": dt.datetime.now().isoformat(timespec="seconds"), **info}
    files = spec["data"] if isinstance(spec["data"], list) else [spec["data"]]
    write_json(ws.resolve_data(files[0]).parent / f"PREPARED-{a.bench}.json", rec)
    print(f"prepared {a.bench} with {name}: {rows} samples readable; record next to the data (PREPARED-{a.bench}.json)")


def cmd_rules(a):
    if not a.update:
        print(scaffold.core_rules())
        return 0
    p = _ws(a).path("AGENTS.md")
    status = scaffold.update_core_rules(p)
    print(f"{status:<8} core rules v{scaffold.CORE_RULES_VERSION} in {p}; project rules kept as they were")
    if status == "updated":
        print("review the diff and commit AGENTS.md")


def cmd_skill(a):
    if not a.install:
        print(scaffold.skill_text(), end="")
        return 0
    for path, status in scaffold.install_skill(Path(a.dir), _csv(a.agents)):
        print(f"{status:<10} {path}")
    print("restart your agent session to load it; then just ask, e.g. \"is my new checkpoint better on <bench>?\"")


def cmd_wait(a):
    """Block until a tmux session (started by --detach) or a queue job ends; exit 3 if still running."""
    if jobqueue.is_job_ref(a.session):
        return jobqueue.wait_job(_ws(a), a.session, a.max_wait)
    t0 = time.time()
    while subprocess.call(["tmux", "has-session", "-t", a.session], stderr=subprocess.DEVNULL) == 0:
        if time.time() - t0 > a.max_wait:
            print(f"{a.session} still running after {a.max_wait}s; call again")
            return 3
        time.sleep(min(30, a.max_wait))
    print(f"{a.session} finished")
    return 0


def cmd_queue(a):
    ws = _ws(a)
    act = a.action
    if act == "add" and a.script:
        if a.bench or a.model or a.plan or a.split or a.protocol or a.concurrency:
            raise config.ConfigError("queue add --script takes no -b / -m / -s / -p / --plan / -j: "
                                     "a script job runs the script, not `vexp run`")
        jid, msg = jobqueue.add_script(ws, a.script, a.script_args, a.priority, a.gpus, a.note)
        print(f"{'added ' + jid if jid != '-' else 'kept  -':<12} {msg}")
        st = jobqueue.Store(ws).read()
        print(f"daemon: {jobqueue.daemon_status(st)['text']}")
        if not jobqueue.daemon_status(st)["alive"]:
            print("WARN  no daemon is running on this site: start one with `vexp queue start`")
        return 0
    if act == "add" and a.script_args:
        raise config.ConfigError(f"queue add: unexpected arguments {a.script_args} (script arguments need --script)")
    if act == "add":
        _apply_plan(ws, a)
        a.split = a.split or "quick"
        out = jobqueue.add(ws, list(_combos(ws, a)), a.priority, a.concurrency, a.gpus, a.note)
        for jid, msg in out:
            print(f"{'added ' + jid if jid != '-' else 'kept  -':<12} {msg}")
        added = sum(j != "-" for j, _ in out)
        st = jobqueue.Store(ws).read()
        print(f"{added} job(s) added, {len(out) - added} already queued; daemon: {jobqueue.daemon_status(st)['text']}")
        if not jobqueue.daemon_status(st)["alive"]:
            print("WARN  no daemon is running on this site: start one with `vexp queue start`")
        return 0
    if act == "ls":
        print(jobqueue.ls(ws, a.all))
    elif act == "show":
        print(jobqueue.show(ws, a.job, a.lines))
    elif act == "skip":
        print(jobqueue.skip(ws, a.job, a.note))
    elif act == "cancel":
        print(jobqueue.cancel(ws, a.job, a.note))
    elif act == "requeue":
        print(jobqueue.requeue(ws, a.job))
    elif act == "edit":
        print(jobqueue.edit_priority(ws, a.job, a.priority))
    elif act in ("pause", "resume"):
        jobqueue.set_flag(ws, "paused", act == "pause")
        print("queue paused: running jobs continue, no new job starts" if act == "pause" else "queue resumed")
    elif act == "stop":
        st = jobqueue.Store(ws).read()
        if not jobqueue.daemon_status(st)["alive"]:
            print("no queue daemon is running")
            return 0
        jobqueue.set_flag(ws, "stop", "now" if a.now else "drain")
        print("daemon stops now: running jobs are interrupted (finished samples kept) and queued again" if a.now
              else "daemon exits when the running job(s) finish; queued jobs stay queued")
    elif act == "start":
        print(jobqueue.start_detached(ws))
    elif act == "daemon":
        return jobqueue.Daemon(ws, poll=a.poll).run(exit_when_empty=a.exit_when_empty)
    elif act == "log":
        print(jobqueue.runlog_entry(ws, a.title, a.who, _commit(ws), a.append))
        if a.append:
            print(f"appended to {ws.path('RUNLOG.md')}")
    return 0


def cmd_assets(a):
    ws = _ws(a)
    if a.action == "add":
        if not a.hf or not a.kind:
            raise config.ConfigError("assets add needs --hf <org>/<repo> and --kind dataset|model")
        assets.add(ws, a.hf, a.kind, a.revision, a.name, _csv(a.used_by) if a.used_by else None,
                   a.token_env, a.jobs, a.dry_run)
        return 0
    res = assets.check(ws, full=a.action == "check" and a.full)
    if a.action == "ls":
        reg = assets.load_registry(assets.shared_root(ws))
        for k in assets.KINDS:
            for n, e in sorted(reg[f"{k}s"].items()):
                b = (e.get("sha256") or {}).get("bytes")
                print(f"{k + 's/' + n:44s} {e.get('source', '?'):40s} {str(e.get('revision', '?'))[:8]}  "
                      f"{(b or 0) / 1e9:7.2f} GB  used by {','.join(e.get('used_by', [])) or '-'}")
        return 0
    for v, key, msg in res:
        print(f"{v:<5} {key}: {msg}")
    worst = "FAIL" if any(v == "FAIL" for v, *_ in res) else ("WARN" if any(v == "WARN" for v, *_ in res) else "PASS")
    print(f"{worst}  {len(res)} asset(s) in {assets.shared_root(ws)}")
    return 1 if worst == "FAIL" else 0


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
    p.add_argument("--dry-run", action="store_true", help="list what would be created, kept or added to; write nothing")
    add("doctor", cmd_doctor, "check the workspace: sites, benches, manifests, models, credentials, agent rules")
    add("list", cmd_list, "list benches (protocols, frozen splits), models and sites")
    p = add("freeze", cmd_freeze, "build and freeze the sample ladder of one or more benches")
    p.add_argument("bench", help="bench name(s), comma-separated")
    p.add_argument("--force", action="store_true")
    p.add_argument("--seed", type=int)
    p.add_argument("--adopt", action="store_true", help="use the splits already in the spec's `manifests` dir; draw nothing")
    p.add_argument("--extend", action="store_true",
                   help="write the next manifest version for the current budgets; old samples stay the prefix, holdout unchanged")
    add("budgets", cmd_budgets, "what difference each ladder rung can see (CI half-widths)")
    p = add("run", cmd_run, "run bench x protocol x model x split (comma lists), resumable, then check")
    p.add_argument("-b", "--bench")
    p.add_argument("-m", "--model")
    p.add_argument("-s", "--split", help="default quick")
    p.add_argument("--plan", help="take bench / model / protocol / split from [plans.NAME] in vexp.toml")
    p.add_argument("-p", "--protocol", help="default: the bench's default_protocol")
    p.add_argument("-j", "--concurrency", type=int)
    p.add_argument("--dry-run", action="store_true", help="show run ids, reusable outputs, model calls and missing confirmations; run nothing")
    for name, fn, h in (("runs", cmd_runs, "list runs"), ("table", cmd_table, "results table with 95%% CIs")):
        p = add(name, fn, h)
        for k in ("bench", "model", "split", "protocol"):
            p.add_argument(f"--{k}")
        if name == "table":
            p.add_argument("--by-stratum", action="store_true")
            p.add_argument("--all", action="store_true", help="also show superseded runs")
            p.add_argument("--metrics", help="extra columns: means of per-sample counts, e.g. mean_tool_calls "
                                             "(default [table] metrics)")
    p = add("index", cmd_index, "update the results index (<storage>/results.sqlite) from the run records")
    p.add_argument("--rebuild", action="store_true", help="read every run again")
    p.add_argument("--schema", action="store_true", help="print tables, columns and views")
    p = add("query", cmd_query, "run one read-only SQL query on the results index")
    p.add_argument("sql")
    p.add_argument("--format", choices=["md", "csv", "json"], default="md")
    p.add_argument("-n", "--limit", type=int, default=100, help="rows shown as md (0: all)")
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
    p = add("prepare", cmd_prepare, "run a bench's registered prepare step (raw data -> JSONL in storage) and record it")
    p.add_argument("bench")
    p = add("gate", cmd_gate, "show the project phase and what it allows; `gate pass` moves on (the researcher's call)")
    p.add_argument("action", nargs="?", choices=["pass"])
    p.add_argument("--said", help="record mode: the researcher's own words")
    p = add("preview", cmd_preview, "render a bench's prompts and check that its scorer accepts the gold answer")
    p.add_argument("bench")
    p.add_argument("-p", "--protocol")
    p.add_argument("-n", type=int, default=3, help="prompts to show")
    p.add_argument("--width", type=int, default=600)
    p = add("manual", cmd_manual, "write or refresh benches/<name>.md, the bench's evaluation manual")
    p.add_argument("bench", nargs="?", help="bench name(s), comma-separated; default: all")
    p = add("adopt", cmd_adopt, "let a model's runs from before its [serve] table count for its [serve] identity "
            "(the serving backend vouches run by run; the researcher confirms)")
    p.add_argument("-m", "--model", required=True, help="comma-separated")
    p.add_argument("--said", help="record mode: the researcher's own words")
    p.add_argument("--show", action="store_true", help="print the check; record nothing")
    p = add("confirm", cmd_confirm, "record the researcher's yes for settings that change results (benches x protocols, models)")
    p.add_argument("-b", "--bench")
    p.add_argument("-p", "--protocol", help="default: every protocol of the bench")
    p.add_argument("-m", "--model")
    p.add_argument("--said", help="record mode: the researcher's own words of approval")
    p.add_argument("--show", action="store_true", help="print the key values to show the researcher; record nothing")
    p.add_argument("--list", action="store_true", help="what is confirmed, changed since, or not confirmed")
    p = add("rules", cmd_rules, "print the current core agent-rules block; --update rewrites it in AGENTS.md")
    p.add_argument("--update", action="store_true", help="replace the core block in this workspace's AGENTS.md, keep the project rules")
    p = add("skill", cmd_skill, "print the agent skill (SKILL.md); --install copies it where Claude Code, Codex and Gemini CLI find it")
    p.add_argument("--install", action="store_true")
    p.add_argument("--agents", default="claude,codex,gemini", help="comma list of claude, codex, gemini")
    p.add_argument("--dir", default="~", help="install root: ~ for every project (default), . for this project only")
    p = add("wait", cmd_wait, "wait for a detached tmux session or a queue job (j<N>) to end (exit 3 = still running)")
    p.add_argument("session", help="tmux session name, or a queue job id such as j7")
    p.add_argument("--max-wait", type=int, default=540)
    p = add("queue", cmd_queue, "job queue on a site: add / ls / show / skip / cancel / requeue / edit jobs; "
                                "pause / resume / start / stop the daemon that runs them")
    qs = p.add_subparsers(dest="action", required=True)
    q = qs.add_parser("add", help="one job per bench x protocol x model x split (same confirmation gate as run), "
                                     "or one script job (--script PATH -- ARGS)")
    q.add_argument("-b", "--bench")
    q.add_argument("-m", "--model")
    q.add_argument("-s", "--split", help="default quick")
    q.add_argument("-p", "--protocol", help="default: the bench's default_protocol")
    q.add_argument("--plan", help="take bench / model / protocol / split from [plans.NAME]")
    q.add_argument("--priority", type=int, default=0, help="higher runs first; ties run in the order added")
    q.add_argument("-j", "--concurrency", type=int, help="passed to `vexp run -j`")
    q.add_argument("--gpus", type=int, default=0, help="GPUs this job holds (counted against the site's gpu_limit); "
                                                       "a script job gets that many idle GPUs as CUDA_VISIBLE_DEVICES")
    q.add_argument("--note")
    q.add_argument("--script", help="a script job: run this git-tracked, committed script of the workspace instead "
                                    "of `vexp run` (arguments after --)")
    q.add_argument("script_args", nargs="*", metavar="-- ARGS", help="script job: arguments, passed without a shell")
    q = qs.add_parser("ls", help="jobs with state, progress, errors, elapsed, ETA")
    q.add_argument("--all", action="store_true", help="include every finished job")
    q = qs.add_parser("show", help="one job: details, events, log tail")
    q.add_argument("job")
    q.add_argument("-n", "--lines", type=int, default=20)
    for name, h in (("skip", "queued -> skipped"), ("cancel", "stop one running (or queued) job; finished samples are kept")):
        q = qs.add_parser(name, help=h)
        q.add_argument("job")
        q.add_argument("--note", help="why (kept in the job and the RUNLOG draft)")
    q = qs.add_parser("requeue", help="failed / cancelled / skipped / done -> queued (resumes the run)")
    q.add_argument("job")
    q = qs.add_parser("edit", help="change a job's priority")
    q.add_argument("job")
    q.add_argument("--priority", type=int, required=True)
    qs.add_parser("pause", help="start no new job (running ones continue)")
    qs.add_parser("resume", help="start jobs again")
    qs.add_parser("start", help="start the daemon in tmux on this site (use with --on <site>)")
    q = qs.add_parser("stop", help="daemon exits after the running job(s); --now interrupts and requeues them")
    q.add_argument("--now", action="store_true")
    q = qs.add_parser("daemon", help="run the daemon in the foreground (what `start` runs in tmux)")
    q.add_argument("--poll", type=float, help="seconds between passes (default [queue] poll_s or 2)")
    q.add_argument("--exit-when-empty", action="store_true", help="exit once nothing is queued or running")
    q = qs.add_parser("log", help="draft a RUNLOG.md entry from jobs finished since the last --append")
    q.add_argument("--title")
    q.add_argument("--who", default="agent")
    q.add_argument("--append", action="store_true")
    p = add("assets", cmd_assets, "shared datasets / model weights: add (download at a pinned revision, add-only), ls, check")
    p.add_argument("action", choices=["add", "ls", "check"])
    p.add_argument("--hf", metavar="ORG/REPO", help="add: the Hugging Face repo")
    p.add_argument("--kind", choices=list(assets.KINDS), help="add: dataset or model")
    p.add_argument("--revision", help="add: branch, tag or commit (default main, pinned to its commit)")
    p.add_argument("--name", help="add: name under <shared>/<kind>s/ (default <repo>@<rev8>)")
    p.add_argument("--used-by", help="add: comma list of projects using it (default this workspace's project)")
    p.add_argument("--token-env", default="HF_TOKEN", help="add: env var holding a token for gated repos")
    p.add_argument("-j", "--jobs", type=int, default=4, help="add: parallel file downloads")
    p.add_argument("--dry-run", action="store_true", help="add: list what would be downloaded")
    p.add_argument("--full", action="store_true", help="check: re-hash every file (slow)")
    p = add("fetch", cmd_fetch, "copy named runs (run.json, predictions.jsonl) from a site to local storage")
    p.add_argument("site")
    p.add_argument("runs", nargs="+")
    return ap


VERBS = ["init", "doctor", "list", "freeze", "budgets", "run", "runs", "table", "index", "query", "show", "cases", "compare",
         "check", "log", "card", "new-bench", "new-model", "prepare", "preview", "manual", "adopt", "confirm", "gate", "rules", "skill", "wait", "fetch", "queue", "assets"]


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
