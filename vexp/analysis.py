"""Read runs back: list / table / wrong cases / paired comparison. Everything is computed by rule
and printed as a short table with a verdict, never as raw id lists to compare by eye.
"""
from __future__ import annotations

from pathlib import Path

from . import stats
from .config import ConfigError, Workspace
from .io import read_json, read_jsonl


def all_runs(ws: Workspace) -> list[dict]:
    out = []
    if ws.runs_dir.is_dir():
        for d in sorted(ws.runs_dir.iterdir()):
            if (d / "run.json").exists():
                out.append(read_json(d / "run.json"))
    return out


def resolve(ws: Workspace, ref: str) -> Path:
    """A run id, or any unique suffix / substring of one."""
    d = ws.runs_dir / ref
    if (d / "run.json").exists():
        return d
    def names(r):  # the id as stored, and with the split's alias (`...-quick-...` for `...-n64-...`)
        out = [r["run_id"]]
        if r.get("split_alias") and r["split_alias"] != r["split"]:
            out.append(r["run_id"].replace(f"-{r['split']}-", f"-{r['split_alias']}-", 1))
        return out
    runs = all_runs(ws)
    hits = [r["run_id"] for r in runs if any(n.endswith(ref) for n in names(r))] or \
           [r["run_id"] for r in runs if any(ref in n for n in names(r))]
    if len(hits) == 1:
        return ws.runs_dir / hits[0]
    if not hits:
        raise ConfigError(f"no run matches {ref!r} (see `vexp runs`)")
    raise ConfigError(f"{ref!r} matches {len(hits)} runs: {', '.join(hits[:6])}")


def preds(run_dir: Path) -> list[dict]:
    p = run_dir / "predictions.jsonl"
    return read_jsonl(p) if p.exists() else []


def fmt_acc(m: dict) -> str:
    if m.get("accuracy") is None:
        return "n/a"
    return f"{100 * m['accuracy']:.1f} ±{100 * (m['ci95'][1] - m['ci95'][0]) / 2:.1f}"


def fmt_mean(name: str, v: float | None) -> str:
    """A mean of a per-sample count; of a 0/1 count named `*_correct` it is a rate, shown in %."""
    return "" if v is None else f"{100 * v:.1f}" if name.endswith("_correct") else f"{v:.2f}"


def table(runs: list[dict], by_stratum: bool = False, means: list[str] = ()) -> str:
    """`means`: extra columns from `_means` (index.records), e.g. `mean_tool_calls`."""
    if not runs:
        return "(no runs)"
    extra = "".join(f" {k.removeprefix('mean_')}{' %' if k.endswith('_correct') else ''} |" for k in means)
    head = f"| bench | split | protocol | model | acc % (95% CI ±) |{extra} scored | err | unparsed |"
    lines = [head, "|" + "---|" * (8 + len(means))]
    for r in sorted(runs, key=lambda r: (r["bench"], r["split"], r["protocol"], r["model"])):
        m = r["metrics"]
        vals = "".join(f" {fmt_mean(k, r.get('_means', {}).get(k))} |" for k in means)
        lines.append(f"| {r['bench']} | {r.get('split_label') or r['split']} | {r['protocol']} | {r['model']} | {fmt_acc(m)} |{vals} "
                     f"{m['n_scored']}/{m['n_total']} | {m['n_error']} | {m['n_unparsed']} |")
        if by_stratum:
            for s, v in m["by_stratum"].items():
                lines.append(f"|  | | | · {s} | {100 * v['accuracy']:.1f} |{' |' * len(means)} {v['n']} | | |")
    return "\n".join(lines)


def grid(cols: list[str], rows: list[tuple]) -> str:
    """Query result as a Markdown table."""
    def cell(v):
        return "" if v is None else f"{v:.4g}" if isinstance(v, float) else str(v).replace("|", "\\|").replace("\n", " ")
    return "\n".join(["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols),
                      *("| " + " | ".join(map(cell, r)) + " |" for r in rows)])


def cases(run_dir: Path, which: str = "wrong", stratum: str | None = None, limit: int = 20) -> list[dict]:
    rows = preds(run_dir)
    sel = {
        "wrong": lambda p: p.get("status") == "ok" and not p.get("correct"),
        "unparsed": lambda p: p.get("parse_status") == "unparsed",
        "error": lambda p: p.get("status") == "error",
        "right": lambda p: p.get("status") == "ok" and p.get("correct"),
    }[which]
    out = [p for p in rows if sel(p) and (stratum is None or str(p.get("stratum")) == stratum)]
    return out[:limit] if limit else out


def compare(a_dir: Path, b_dir: Path, group_of: dict[str, str] | None = None) -> dict:
    """Paired comparison of two runs on their common samples. With `group_of` (sample -> group, for
    benches with a group_key) it adds a cluster-bootstrap CI of the difference."""
    A = {p["sample_id"]: p for p in preds(a_dir) if p.get("status") == "ok"}
    B = {p["sample_id"]: p for p in preds(b_dir) if p.get("status") == "ok"}
    ra, rb = read_json(a_dir / "run.json"), read_json(b_dir / "run.json")
    common = sorted(set(A) & set(B))
    n11 = sum(A[s]["correct"] and B[s]["correct"] for s in common)
    n00 = sum(not A[s]["correct"] and not B[s]["correct"] for s in common)
    gained = [s for s in common if not A[s]["correct"] and B[s]["correct"]]   # B right, A wrong
    lost = [s for s in common if A[s]["correct"] and not B[s]["correct"]]     # B wrong, A right
    same_text = sum((A[s].get("response") or "").strip() == (B[s].get("response") or "").strip() for s in common)
    p = stats.mcnemar(len(gained), len(lost))
    n = len(common)
    return {"a": ra["run_id"], "b": rb["run_id"], "n_common": n,
            "same_samples": ra.get("manifest_sha256") == rb.get("manifest_sha256"),
            "only_a": len(set(A) - set(B)), "only_b": len(set(B) - set(A)),
            "acc_a": (n11 + len(lost)) / n if n else None, "acc_b": (n11 + len(gained)) / n if n else None,
            "both_right": n11, "both_wrong": n00, "gained": gained, "lost": lost, "same_text": same_text,
            "p_mcnemar": p, "verdict": stats.verdict(p, len(gained) + len(lost)),
            **({"cluster_ci": _cluster_ci(A, B, common, group_of)} if group_of and n else {})}


def _cluster_ci(A: dict, B: dict, common: list[str], group_of: dict[str, str]) -> dict:
    diffs: dict[str, list[int]] = {}
    for s in common:
        diffs.setdefault(str(group_of.get(s, s)), []).append(int(B[s]["correct"]) - int(A[s]["correct"]))
    return stats.cluster_bootstrap_delta(diffs)


def compare_text(c: dict, show: int = 10) -> str:
    n = c["n_common"]
    if not n:
        return f"A={c['a']}\nB={c['b']}\nno common scored samples"
    lines = [f"A = {c['a']}", f"B = {c['b']}",
             f"common samples: {n}" + ("" if c["same_samples"] else f"  (different manifests: only A {c['only_a']}, only B {c['only_b']})"),
             "", "| | B right | B wrong |", "|---|---|---|",
             f"| A right | {c['both_right']} | {len(c['lost'])} (lost) |",
             f"| A wrong | {len(c['gained'])} (gained) | {c['both_wrong']} |", "",
             f"acc A {100 * c['acc_a']:.1f}%  ->  acc B {100 * c['acc_b']:.1f}%   "
             f"(Δ {100 * (c['acc_b'] - c['acc_a']):+.1f} pts)",
             f"exact McNemar p = {c['p_mcnemar']:.3g}  ->  {c['verdict']}",
             *([f"cluster bootstrap 95% CI of Δ over {c['cluster_ci']['n_groups']} groups: "
                f"[{100 * c['cluster_ci']['lo']:+.1f}, {100 * c['cluster_ci']['hi']:+.1f}] pts"
                + ("  (includes 0)" if c['cluster_ci']['lo'] <= 0 <= c['cluster_ci']['hi'] else "")]
               if c.get("cluster_ci", {}).get("lo") is not None else []),
             f"identical final text on {c['same_text']}/{n} samples"]
    if show:
        if c["gained"]:
            lines.append(f"gained (first {min(show, len(c['gained']))}): {', '.join(c['gained'][:show])}")
        if c["lost"]:
            lines.append(f"lost   (first {min(show, len(c['lost']))}): {', '.join(c['lost'][:show])}")
    return "\n".join(lines)
