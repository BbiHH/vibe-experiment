"""Identity adoption: let a model's outputs from before it got a `[serve]` table count as its own.

`[serve]` joins the model identity (server settings change outputs), so adding it to a model that has
already been run gives the model a new identity, and `vexp run` would call the model again for every
sample it has already answered. When those earlier runs were in fact served with exactly the settings
now written in `[serve]`, `vexp adopt -m <model>` records that, and their outputs become reusable.

Nothing is assumed:
  * candidates are only runs of this model whose identity equals the identity the model has without
    `[serve]` (every other identity key unchanged: same name, generation settings, ...);
  * the serving backend (`[queue] serving`) must vouch, run by run, that each run was served with the
    `[serve]` settings: `verify_adopt(group, runs) -> {run_id: (ok, reason)}`, from its own evidence
    (server logs, launch records). A backend without `verify_adopt`, or a run it cannot vouch for, is
    not adopted;
  * the researcher confirms, as for `vexp confirm` (record mode: their own words; tty mode: at a
    terminal); `--show` prints the check and records nothing.

Adopted runs are listed in `<storage>/adopted.toml`, beside the runs they name (append-only, written
here; do not edit by hand), with the model, the old and new identity, the run ids, the date, the
researcher's words and the backend's reasons. Run it on the site that holds the runs
(`vexp --on <site> adopt ...`); it prints a DECISIONS.md line to add in the workspace. Reuse then takes
outputs from runs of the current identity and from the adopted runs of that identity.
"""
from __future__ import annotations

import datetime as dt
import json
import tomllib

from . import models, serving
from .config import ConfigError, Workspace
from .io import read_json, stable_hash

FILE = "adopted.toml"


def identity_without_serve(mspec: dict) -> str:
    """The identity this spec had before `[serve]` was added (same rule as models.load_spec)."""
    return stable_hash({k: mspec.get(k) for k in models.IDENTITY_KEYS if k in mspec and k != "serve"})


def path(ws: Workspace):
    return ws.storage / FILE


def entries(ws: Workspace) -> list[dict]:
    p = path(ws)
    return tomllib.loads(p.read_text(encoding="utf-8")).get("adopted", []) if p.exists() else []


def adopted_runs(ws: Workspace, identity: str) -> set[str]:
    """Run ids whose outputs count as outputs of `identity`."""
    return {r for e in entries(ws) if e.get("to") == identity for r in e.get("runs", [])}


def candidates(ws: Workspace, mspec: dict) -> list[dict]:
    """run.json of every run of this model under its identity without `[serve]`, not yet adopted."""
    if not isinstance(mspec.get("serve"), dict):
        raise ConfigError(f"models/{mspec['name']}.toml has no [serve] table: its identity has not changed, "
                          "nothing to adopt")
    old, done = identity_without_serve(mspec), adopted_runs(ws, mspec["_identity"])
    out = []
    if not ws.runs_dir.exists():
        return out
    for d in sorted(ws.runs_dir.iterdir()):
        p = d / "run.json"
        if not p.exists():
            continue
        m = read_json(p)
        if m.get("model") == mspec["name"] and m.get("model_identity") == old and m["run_id"] not in done:
            out.append(m)
    return out


def check(ws: Workspace, name: str) -> dict:
    """{"model", "from", "to", "ok": [(run_id, reason)], "refused": [(run_id, reason)]}."""
    from .jobqueue import queue_settings
    from .registry import SERVING, load_plugins
    mspec = models.load_spec(ws, name)
    group = serving.group_of(mspec)
    runs = candidates(ws, mspec)
    res = {"model": name, "from": identity_without_serve(mspec), "to": mspec["_identity"], "ok": [], "refused": []}
    if not runs:
        return res
    backend_name = queue_settings(ws)["serving"]
    load_plugins(ws.root)
    if not backend_name or backend_name not in SERVING:
        raise ConfigError("adoption needs the serving backend's evidence: set [queue] serving = \"<backend>\" "
                          "to a registered @register_serving backend")
    backend = SERVING[backend_name](ws)
    verify = getattr(backend, "verify_adopt", None)
    if verify is None:
        raise ConfigError(f"serving backend {backend_name!r} has no verify_adopt(group, runs): it cannot vouch "
                          "for how earlier runs were served, so nothing is adopted")
    verdicts = verify(group, runs) or {}
    for m in runs:
        ok, why = verdicts.get(m["run_id"], (False, "backend gave no verdict"))
        res["ok" if ok else "refused"].append((m["run_id"], str(why)))
    return res


def describe(res: dict) -> list[str]:
    lines = [f"model {res['model']}: adopt outputs of identity {res['from']} as {res['to']} (its [serve] identity)",
             f"  runs vouched for  {len(res['ok'])}", f"  runs refused      {len(res['refused'])}"]
    for rid, why in res["refused"]:
        lines.append(f"    refused {rid}: {why}")
    reasons = sorted({why for _, why in res["ok"]})
    for why in reasons[:5]:
        lines.append(f"    evidence: {why}")
    return lines


def record(ws: Workspace, res: dict, said: str, how: str) -> str | None:
    """Append the adoption to <storage>/adopted.toml; returns the DECISIONS.md line for the workspace."""
    if not res["ok"]:
        return None
    now = dt.datetime.now().astimezone().isoformat(timespec="minutes")
    q = lambda v: json.dumps(v, ensure_ascii=False)  # noqa: E731
    rows = ["", "[[adopted]]", f"model = {q(res['model'])}", f"from = {q(res['from'])}", f"to = {q(res['to'])}",
            f"date = {q(now)}", f"mode = {q(how)}", f"said = {q(said)}",
            "runs = [" + ", ".join(q(r) for r, _ in res["ok"]) + "]",
            "evidence = [" + ", ".join(q(w) for w in sorted({w for _, w in res["ok"]})) + "]"]
    p = path(ws)
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text("# Runs whose outputs count for a model's [serve] identity (written by `vexp adopt`; "
                     "do not edit by hand).\n", encoding="utf-8")
    with open(p, "a", encoding="utf-8") as fh:
        fh.write("\n".join(rows) + "\n")
    return (f"- {now} · adopted {len(res['ok'])} run(s) of model {res['model']} "
            f"({res['from']} -> {res['to']}, {how}) · \"{said}\"")
