"""Researcher confirmation of settings that change results, enforced by `vexp run`.

What needs a yes: every bench x protocol (data, keys, prompt, scorer, judge, sampling) and every
model (the settings in its identity, judge models included) used by a run above `smoke`. A
confirmation is stored as a fingerprint of those settings; change one and it no longer counts.

    confirmed.toml   machine-readable, in the workspace repo: one [[confirmed]] per object
    DECISIONS.md     one human-readable line per confirmation (date, object, the user's words)

Modes (`[confirm] mode` in vexp.toml):
    record  (default) the agent shows the key values (`vexp confirm ... --show`), gets the user's yes in
            chat and records it with the user's own words: `vexp confirm ... --said "<their words>"`.
    tty     only a person at a real terminal can confirm (types `yes`); agents cannot.
    off     no confirmation (shown as a WARN by `vexp doctor`).

`smoke` runs need no confirmation: they only check that the pipeline works.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import tomllib

from . import benches, models
from .config import ConfigError, Workspace
from .io import stable_hash

FILE = "confirmed.toml"
MODES = ("record", "tty", "off")
EXEMPT_SPLITS = ("smoke",)


def mode(ws: Workspace) -> str:
    m = ws.data.get("confirm", {}).get("mode", "record")
    if m not in MODES:
        raise ConfigError(f"vexp.toml: [confirm] mode must be one of {', '.join(MODES)}, not {m!r}")
    return m


def bench_fingerprint(ws: Workspace, spec: dict, protocol: str) -> str:
    sampling = {"budgets": spec.get("budgets", ws.budgets), "holdout": spec.get("holdout", ws.holdout),
                "seed": spec.get("seed", ws.seed),
                **{k: spec.get(k) for k in ("stratum_key", "group_key", "balance_key", "max_per_group")}}
    return stable_hash({"run": benches.run_hash(spec, protocol), "sampling": sampling})[:16]


def model_fingerprint(mspec: dict) -> str:
    return mspec["_identity"][:16]


def entries(ws: Workspace) -> list[dict]:
    p = ws.path(FILE)
    if not p.exists():
        return []
    try:
        return tomllib.loads(p.read_text(encoding="utf-8")).get("confirmed", [])
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{p}: {e}") from None


def is_confirmed(ws: Workspace, kind: str, name: str, fp: str, protocol: str | None = None) -> bool:
    return any(e.get("kind") == kind and e.get("name") == name and e.get("fingerprint") == fp
               and (protocol is None or e.get("protocol") == protocol) for e in entries(ws))


def objects(ws: Workspace, bench: str, protocol: str, model: str) -> list[tuple[str, str, str | None, str]]:
    """(kind, name, protocol, fingerprint) of everything one run depends on."""
    spec = benches.load_spec(ws, bench)
    out = [("bench", bench, protocol, bench_fingerprint(ws, spec, protocol)),
           ("model", model, None, model_fingerprint(models.load_spec(ws, model)))]
    if spec.get("judge", {}).get("model"):
        j = spec["judge"]["model"]
        out.append(("model", j, None, model_fingerprint(models.load_spec(ws, j))))
    return out


def missing(ws: Workspace, bench: str, protocol: str, model: str, split: str) -> list[str]:
    """Unconfirmed objects a run would use (empty when confirmation is off or the split is exempt)."""
    from . import ladder
    if mode(ws) == "off" or ladder.is_smoke(ws, bench, split):  # by rank: n4 is `smoke` too
        return []
    return [f"{k} {n}" + (f" (protocol {p})" if p else "") for k, n, p, fp in objects(ws, bench, protocol, model)
            if not is_confirmed(ws, k, n, fp, p)]


def require(ws: Workspace, bench: str, protocol: str, model: str, split: str) -> None:
    miss = missing(ws, bench, protocol, model, split)
    if miss:
        flags = f"-b {bench} -p {protocol} -m {model}"
        how = ("ask the user to run it in a terminal" if mode(ws) == "tty"
               else f'get their yes, then `vexp confirm {flags} --said "<their words>"`')
        raise ConfigError(f"not confirmed by the researcher: {', '.join(miss)}.\n"
                          f"  Show the user the key values (`vexp confirm {flags} --show`), {how}.\n"
                          f"  ({split} runs change results; only smoke runs need no confirmation.)")


# ------------------------------------------------------------------ what the user is shown

def _short(v, n=300) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    s = s.replace("\n", " ⏎ ")
    return s if len(s) <= n else s[:n] + " ..."


def describe_bench(ws: Workspace, bench: str, protocol: str) -> list[str]:
    spec = benches.load_spec(ws, bench)
    p = spec["protocols"].get(protocol)
    if p is None:
        raise ConfigError(f"bench {bench}: unknown protocol {protocol!r} (have: {', '.join(spec['protocols'])})")
    src = spec.get("source", {})
    lines = [f"bench {bench} / protocol {protocol}",
             f"  data          {_short(spec['data'])}",
             f"  source        {src.get('url') or '(empty)'} @ {src.get('revision') or '(no revision)'}",
             f"  keys          id={spec.get('id_key', 'id')} answer={spec.get('answer_key', 'answer')} "
             f"stratum={spec.get('stratum_key') or '-'} group={spec.get('group_key') or '-'} "
             f"balance={spec.get('balance_key') or '-'} image={spec.get('image_key') or '-'}",
             f"  sampling      budgets={spec.get('budgets', ws.budgets)} holdout={spec.get('holdout', ws.holdout)} "
             f"seed={spec.get('seed', ws.seed)}" + (f" max_per_group={spec['max_per_group']}" if spec.get("max_per_group") else ""),
             f"  scorer        {spec['scorer']}",
             f"  prompt        {_short(p.get('prompt', ''))}"]
    if p.get("system"):
        lines.append(f"  system        {_short(p['system'])}")
    if p.get("transform"):
        lines.append(f"  transform     {p['transform']} (plugin)")
    if spec.get("judge"):
        j = spec["judge"]
        lines.append(f"  judge         model={j.get('model')} prompt={_short(j.get('prompt', ''), 160)}")
    m = spec.get("method", {})
    lines.append(f"  method        {m.get('reference') or '(no [method] reference)'}"
                 + (f"; deviations: {_short(m.get('deviations'))}" if m.get("deviations") else ""))
    risks = []
    if not src.get("url"):
        risks.append("[source] url is empty")
    if not m.get("reference"):
        risks.append("no [method] reference: say which official or community implementation this follows")
    lines.append("  risks         " + ("; ".join(risks) if risks else "none found"))
    return lines


def describe_model(ws: Workspace, name: str) -> list[str]:
    s = models.load_spec(ws, name)
    ident = {k: s.get(k) for k in models.IDENTITY_KEYS if k in s}
    lines = [f"model {name}", f"  identity      {json.dumps(ident, ensure_ascii=False)}"]
    if s.get("base_url"):
        lines.append(f"  endpoint      {s['base_url']} (transport, not part of the identity)")
    defaults = [k for k in ("temperature", "max_tokens") if k not in s]
    if defaults and s.get("kind") == "openai":
        lines.append(f"  defaults      {', '.join(defaults)} not set: temperature 0.0 / max_tokens 1024 apply")
    return lines


# ------------------------------------------------------------------ recording

def _q(v: str) -> str:
    return json.dumps(v, ensure_ascii=False)


def record(ws: Workspace, kind: str, name: str, fp: str, said: str, how: str, protocol: str | None = None) -> None:
    now = dt.datetime.now().astimezone().isoformat(timespec="minutes")
    rows = [f"\n[[confirmed]]", f"kind = {_q(kind)}", f"name = {_q(name)}"]
    if protocol:
        rows.append(f"protocol = {_q(protocol)}")
    rows += [f"fingerprint = {_q(fp)}", f"date = {_q(now)}", f"mode = {_q(how)}", f"said = {_q(said)}"]
    p = ws.path(FILE)
    if not p.exists():
        p.write_text("# Settings the researcher confirmed (written by `vexp confirm`; do not edit by hand).\n",
                     encoding="utf-8")
    with open(p, "a", encoding="utf-8") as fh:
        fh.write("\n".join(rows) + "\n")
    obj = f"{kind} {name}" + (f" / {protocol}" if protocol else "")
    d = ws.path("DECISIONS.md")
    if not d.exists():
        d.write_text("# DECISIONS\n\nWhat the researcher decided, one line each (appended by `vexp confirm`).\n\n",
                     encoding="utf-8")
    with open(d, "a", encoding="utf-8") as fh:
        fh.write(f"- {now} · confirmed {obj} (fingerprint {fp}, {how}) · \"{said}\"\n")


def ask_tty(lines: list[str]) -> str:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ConfigError("[confirm] mode = tty: only a person at a terminal can confirm. "
                          "Ask the user to run this same command in their own terminal.")
    print("\n".join(lines))
    ans = input("\nThese settings change results. Type yes to confirm: ").strip()
    if ans.lower() != "yes":
        raise ConfigError("not confirmed")
    return "yes (typed at a terminal)"


# ------------------------------------------------------------------ project phases (optional)
# [phases] order = ["setup", "calibration", "main", "analysis"]; results_from = "main"
# The current phase is the first one not yet passed; passing a phase is the researcher's call,
# recorded like a confirmation (kind = "gate"). Before `results_from`, results-grade splits are refused.

RESULT_SPLITS = ("validation", "holdout", "full")


def phases(ws: Workspace) -> dict | None:
    ph = ws.data.get("phases")
    if not ph:
        return None
    order = list(ph.get("order", []))
    if not order:
        raise ConfigError("vexp.toml: [phases] needs `order`")
    rf = ph.get("results_from", order[-1])
    if rf not in order:
        raise ConfigError(f"vexp.toml: [phases] results_from {rf!r} is not in order {order}")
    passed = [e["name"] for e in entries(ws) if e.get("kind") == "gate"]
    i = 0
    while i < len(order) and order[i] in passed:
        i += 1
    return {"order": order, "results_from": rf, "current": order[i] if i < len(order) else None,
            "index": i, "results_index": order.index(rf)}


def require_phase(ws: Workspace, split: str, bench: str | None = None) -> None:
    """Results-grade splits (validation by rank and above, holdout, full) wait for `results_from`."""
    from . import ladder
    ph = phases(ws)
    if ph and ladder.is_results_grade(ws, bench, split) and ph["index"] < ph["results_index"]:
        raise ConfigError(f"phase {ph['current']!r}: {split} runs wait for phase {ph['results_from']!r} "
                          f"(`vexp gate` shows where the project is; passing a phase is the researcher's call)")
