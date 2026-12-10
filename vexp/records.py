"""Experiment records: `vexp card` turns a question and its runs into an experiment card.

    experiments/EXP-007-is-ckpt-b-better.md question, runs with CIs and checks, paired verdicts
                                            (every run against the first), per-stratum deltas,
                                            and Hypothesis / Conclusion sections to fill in
    experiments/INDEX.md                    one line per card: id, date, question, result

Cards are drafted from run data, so nobody copies numbers by hand; the human or agent writes only
the parts that need judgement. RUNLOG.md (`vexp log`) stays the append-only log of what ran;
cards are the organised answer to one question.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from . import analysis, checks
from .config import ConfigError, Workspace
from .io import read_json

INDEX_HEAD = "# Experiments\n\n| id | date | question | result |\n|---|---|---|---|\n"


def next_id(exp_dir: Path) -> str:
    nums = [int(m.group(1)) for p in exp_dir.glob("EXP-*.md") if (m := re.match(r"EXP-(\d+)", p.name))]
    return f"EXP-{max([0, *nums]) + 1:03d}"


def slug(title: str) -> str:
    s = re.sub(r"[^\w]+", "-", title.lower()).strip("-")
    return s[:48].rstrip("-") or "experiment"


def _delta_by_stratum(a: dict, b: dict) -> list[str]:
    sa, sb = a["metrics"]["by_stratum"], b["metrics"]["by_stratum"]
    rows = []
    for s in sorted(set(sa) & set(sb)):
        d = 100 * (sb[s]["accuracy"] - sa[s]["accuracy"])
        rows.append(f"| {s} | {100 * sa[s]['accuracy']:.1f} | {100 * sb[s]['accuracy']:.1f} | {d:+.1f} | {sb[s]['n']} |")
    return rows


def card(ws: Workspace, title: str, refs: list[str], commit: str = "?", who: str = "agent") -> tuple[Path, str]:
    """Write an experiment card for `refs` (first run = control); return (path, one-line result)."""
    exp_dir = ws.path("experiments")
    exp_dir.mkdir(exist_ok=True)
    eid = next_id(exp_dir)
    dirs = [analysis.resolve(ws, r) for r in refs]
    runs = [read_json(d / "run.json") for d in dirs]
    smoke = [r["run_id"] for r in runs if (r.get("split_alias") or r.get("split")) == "smoke"]
    if smoke:
        raise ConfigError(f"smoke runs only check the pipeline and are not results: {', '.join(smoke)}")
    today = dt.date.today().isoformat()

    lines = [f"# {eid} — {title}", "",
             f"- date: {today}; by: {who}; site: {ws.site.name}; workspace commit: {commit}",
             f"- control: `{runs[0]['run_id']}`", "",
             "**Hypothesis** (what we expected, and why):", "", "<!-- fill in -->", "",
             "## Runs", "", "| run | acc % (95% CI ±) | scored | unparsed | checks |", "|---|---|---|---|---|"]
    for d, r in zip(dirs, runs):
        m = r["metrics"]
        lines.append(f"| `{r['run_id']}` | {analysis.fmt_acc(m)} | {m['n_scored']}/{m['n_total']} | "
                     f"{m['n_unparsed']} | {checks.worst(checks.check_run(ws, d))} |")
    unconf = [r["run_id"] for r in runs if r.get("confirmed") is False]
    if unconf:
        lines += ["", f"**Caveat:** run with settings the researcher had not confirmed: {', '.join(unconf)}"]

    results = []
    for d, r in zip(dirs[1:], runs[1:]):
        lines += ["", f"## `{r['protocol']} / {r['model']}` vs `{runs[0]['protocol']} / {runs[0]['model']}`", ""]
        if (r["bench"], r["split"]) != (runs[0]["bench"], runs[0]["split"]):
            lines.append(f"not compared: different bench or split ({r['bench']}:{r['split']})")
            continue
        c = analysis.compare(dirs[0], d)
        lines += ["```", analysis.compare_text(c, show=5), "```"]
        if c["n_common"]:
            delta = 100 * (c["acc_b"] - c["acc_a"])
            results.append(f"{r['protocol']}/{r['model']}: {delta:+.1f} pts, {c['verdict'].split(' (')[0]} (n={c['n_common']})")
            rows = _delta_by_stratum(runs[0], r)
            if rows:
                lines += ["", "| stratum | control % | this % | Δ pts | n |", "|---|---|---|---|---|", *rows]

    result = "; ".join(results) or "single run: " + analysis.fmt_acc(runs[0]["metrics"])
    lines += ["", "## Conclusion", "", f"Draft from the data: {result}.", "",
              "<!-- one-sentence answer, where the effect is, caveats (split, unparsed, errors), next step -->", ""]
    path = exp_dir / f"{eid}-{slug(title)}.md"
    path.write_text("\n".join(lines))

    index = exp_dir / "INDEX.md"
    if not index.exists():
        index.write_text(INDEX_HEAD)
    with open(index, "a") as fh:
        fh.write(f"| [{eid}]({path.name}) | {today} | {title.replace('|', '/')} | {result.replace('|', '/')} |\n")
    return path, result
