"""A bench's evaluation manual: `vexp preview` (does it render, does the scorer accept the gold?) and
`benches/<name>.md` (`vexp manual`), the page a person reads to know how this bench is evaluated.

The manual has a generated part, rebuilt from the spec, the frozen manifests, the preview and the
runs every time `vexp manual <bench>` runs, and a part the researcher writes (what the bench
measures, known issues), which is kept as it is.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import benches, manifests
from .config import ConfigError, Workspace
from .io import read_json
from .registry import JUDGE_SCORERS, SCORERS
from .scorers import _gold_letter

BEGIN, END = "<!-- vexp:manual generated -->", "<!-- /vexp:manual -->"


def _gold_replies(sample: dict, spec: dict) -> list[str]:
    """Replies a correct model might give, in several common shapes; a scorer should accept one."""
    g = sample.get(spec.get("answer_key", "answer"))
    first = g[0] if isinstance(g, list) and g else g
    out = [f"<answer>{first}</answer>", str(first), f"Answer: {first}", f"The answer is {first}."]
    try:
        letter = _gold_letter(sample, spec)
        if len(letter) == 1:
            out = [f"Answer: {letter}", f"The answer is ({letter}).", f"<answer>{letter}</answer>"] + out
    except Exception:
        pass
    return out


def preview(ws: Workspace, bench: str, protocol: str | None = None, n: int = 3, check: int = 200) -> dict:
    spec = benches.load_spec(ws, bench)
    protocol = protocol or benches.default_protocol(spec)
    samples = benches.load_samples(ws, spec)
    try:
        order = [r["sample_id"] for r in manifests.load(ws, bench, "quick")]
        by_id = {s["sample_id"]: s for s in samples}
        samples = [by_id[i] for i in order if i in by_id] + [s for s in samples if s["sample_id"] not in set(order)]
    except (ConfigError, OSError, ValueError):  # not frozen yet: file order
        pass
    shown, render_fail = [], []
    for s in samples[:check]:
        try:
            prompt, extra = benches.render(spec, protocol, s, ws)
        except (ConfigError, KeyError, IndexError, ValueError) as e:
            render_fail.append(f"{s['sample_id']}: {e}")
            continue
        if len(shown) < n:
            shown.append({"sample_id": s["sample_id"], "prompt": prompt, "images": len(extra.get("images", [])),
                          "system": extra.get("system"), "gold": s.get(spec.get("answer_key", "answer"))})
    scorer = SCORERS[spec["scorer"]]
    if spec["scorer"] in JUDGE_SCORERS:
        self_check = {"level": "SKIP", "message": f"{spec['scorer']}: the judge is not called by preview; "
                                                  "read a smoke run's verdicts"}
    else:
        rejected, crashed = [], []
        for s in samples[:check]:
            ok = False
            for reply in _gold_replies(s, spec):
                try:
                    if scorer(reply, s, spec).get("correct") == 1:
                        ok = True
                        break
                except Exception as e:
                    crashed.append(f"{s['sample_id']}: {type(e).__name__}: {e}")
                    break
            if not ok:
                rejected.append(s["sample_id"])
        tried = min(check, len(samples))
        if crashed:
            self_check = {"level": "FAIL", "message": f"scorer crashed on {len(crashed)}/{tried}", "samples": crashed[:5]}
        elif rejected:
            self_check = {"level": "WARN", "message": f"scorer accepted no gold-shaped reply on {len(rejected)}/{tried} "
                          "(fine for unusual formats; otherwise check answer_key / options_key)", "samples": rejected[:8]}
        else:
            self_check = {"level": "PASS", "message": f"scorer accepts a gold-shaped reply on {tried}/{tried} samples"}
    p = spec["protocols"][protocol]
    hidden = [k for k in (spec.get("answer_key", "answer"), *spec.get("private_keys", []))
              if "{" + k + "}" in p.get("prompt", "") + p.get("system", "")]
    if hidden:
        render = {"level": "FAIL", "message": f"the prompt shows the gold answer or a private field: {', '.join(hidden)}"}
    elif render_fail:
        render = {"level": "FAIL", "message": f"{len(render_fail)} samples do not render", "samples": render_fail[:5]}
    else:
        render = {"level": "PASS", "message": f"{min(check, len(samples))} prompts render"}
    return {"bench": bench, "protocol": protocol, "examples": shown, "render": render, "scorer_check": self_check}


def preview_text(p: dict, width: int = 600) -> str:
    lines = [f"# {p['bench']} / {p['protocol']}"]
    for ex in p["examples"]:
        lines += ["", f"--- {ex['sample_id']}  (gold {ex['gold']!r}"
                  + (f", {ex['images']} image(s)" if ex["images"] else "") + ")"]
        if ex["system"]:
            lines.append(f"[system] {ex['system'][:width]}")
        lines.append(ex["prompt"][:width] + (" ..." if len(ex["prompt"]) > width else ""))
    lines.append("")
    for k in ("render", "scorer_check"):
        c = p[k]
        lines.append(f"{c['level']:<4}  {k:<13} {c['message']}")
        if c.get("samples") and c["level"] != "PASS":
            lines.append(f"      {'':<13} {', '.join(map(str, c['samples']))}")
    return "\n".join(lines)


# ------------------------------------------------------------------ benches/<name>.md

HUMAN = """
## What it measures
<!-- One paragraph, written by the researcher: the capability, why this bench, what it cannot tell. -->

## Known issues
<!-- One line each: noisy items, ambiguous golds, deviations still open. -->
"""


def _runs(ws: Workspace, bench: str) -> list[dict]:
    out = []
    if ws.runs_dir.exists():
        for d in sorted(ws.runs_dir.iterdir()):
            if (d / "run.json").exists():
                r = read_json(d / "run.json")
                if r.get("bench") == bench:
                    out.append(r)
    return out


def generated(ws: Workspace, bench: str) -> str:
    spec = benches.load_spec(ws, bench)
    src, m = spec.get("source", {}), spec.get("method", {})
    L = [BEGIN, f"# {bench}", "", "_Generated by `vexp manual " + bench + "` from the spec, manifests and runs; "
         "edit the spec, not this part._", "", "## Source and method", "",
         "| | |", "|---|---|",
         f"| data | `{json.dumps(spec['data'], ensure_ascii=False)}` |",
         f"| source | {src.get('url') or '**missing**'} @ `{src.get('revision') or 'no revision'}`; license {src.get('license') or '?'} |",
         f"| follows | {m.get('reference') or '**missing**'} {('— ' + m['ref']) if m.get('ref') else ''} |",
         f"| deviations | {'; '.join(m.get('deviations') or []) or 'none recorded'} |",
         f"| scorer | `{spec['scorer']}`" + (f", judge `{spec['judge'].get('model')}`" if spec.get("judge") else "") + " |",
         f"| keys | id `{spec.get('id_key', 'id')}`, answer `{spec.get('answer_key', 'answer')}`, stratum `{spec.get('stratum_key') or '-'}`, "
         f"group `{spec.get('group_key') or '-'}`, image `{spec.get('image_key') or '-'}` |", ""]
    L += ["## Samples", ""]
    try:
        rep = manifests.report(ws, bench)
        L += ["| split | n | per stratum |", "|---|---|---|"]
        order = ["smoke", "quick", "standard", "validation", "holdout", "full"]
        for name, v in sorted(rep["splits"].items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else 99):
            L.append(f"| {name} | {v['actual']}{' (short by ' + str(v['shortfall']) + ')' if v['shortfall'] else ''} | "
                     f"{json.dumps(v['by_stratum'], ensure_ascii=False)[:120]} |")
        L.append(f"\nFrozen with `{rep['algorithm']}`, seed {rep['seed']}, pool {rep['pool']}"
                 + (f", {rep['group_cap']['excluded']} excluded by max_per_group" if rep.get("group_cap") else "") + ".")
    except (ConfigError, OSError, ValueError, KeyError):
        L.append("Not frozen yet (`vexp freeze " + bench + "`).")
    L += ["", "## Protocols", ""]
    for name, p in spec["protocols"].items():
        L += [f"### `{name}`" + (f" (transform `{p['transform']}`)" if p.get("transform") else ""), "", "```text",
              (f"[system] {p['system']}\n" if p.get("system") else "") + p.get("prompt", ""), "```", ""]
    pv = preview(ws, bench)
    L += ["## Checks", "", f"- render: {pv['render']['level']} — {pv['render']['message']}",
          f"- scorer self-check: {pv['scorer_check']['level']} — {pv['scorer_check']['message']}", ""]
    runs = _runs(ws, bench)
    L += ["## Runs", ""]
    if runs:
        L += ["| run | acc | scored | confirmed |", "|---|---|---|---|"]
        for r in runs[-15:]:
            mt = r["metrics"]
            acc = "n/a" if mt["accuracy"] is None else f"{100 * mt['accuracy']:.1f}%"
            L.append(f"| `{r['run_id']}` | {acc} | {mt['n_scored']}/{mt['n_total']} | {'yes' if r.get('confirmed') else 'no'} |")
    else:
        L.append("No runs yet.")
    L += ["", END]
    return "\n".join(L)


def write(ws: Workspace, bench: str) -> Path:
    p = ws.path("benches", f"{bench}.md")
    gen = generated(ws, bench)
    if p.exists():
        old = p.read_text(encoding="utf-8")
        if BEGIN in old and END in old:
            text = re.sub(re.escape(BEGIN) + ".*?" + re.escape(END), lambda _: gen, old, count=1, flags=re.S)
        else:
            text = gen + "\n" + old
    else:
        text = gen + "\n" + HUMAN
    p.write_text(text, encoding="utf-8")
    return p
