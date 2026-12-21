"""Run one (bench, protocol, model, split) and score it.

Output: `<storage>/runs/<run_id>/`
    predictions.jsonl   one record per sample (prompt hash, response, parsed, correct, status, attempts)
    run.json            settings, identity hashes, workspace commit, metrics, timing

run_id = <bench>-<protocol>-<model>-<split>-<hash> (`run_id_v2`). The hash covers what changes one
sample's output under this protocol (the bench's data, keys, scorer and judge, this protocol's prompt,
the model identity, the judge identity, the manifest checksum) and nothing else: not provenance or
documentation (`[source]`, `[method]`), not other protocols, not transport (concurrency, timeouts).

Behaviour, the same for every workspace:
- Confirmation: runs above `smoke` use only settings the researcher confirmed (`vexp confirm`).
- No gold for the model: a model receives the sample without its answer and `private_keys`; only
  `mock` models (and specs with `sees_gold = true`, for test doubles) get the gold. Protocol
  transforms see the whole sample: a condition that uses gold information (an oracle crop) is a
  deliberate, named protocol.
- Retries: an infrastructure error is retried `retries` times (default 2) with backoff, every failed
  attempt recorded; what still fails is an error, retried on the next run of the same command,
  never scored, counted in every report.
- Reuse: before calling the model, vexp looks for an earlier answer of the same model identity to the
  exact same input (`input_hash`) in any run and re-scores it, so climbing the ladder runs only the
  new samples and changing a scorer costs no model calls.
- One process per run: a lock file stops a second agent from running the same run at the same time.
- Provenance: run.json records the workspace git commit, whether it had uncommitted changes, and
  the vexp version.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import socket
import subprocess
import threading
import time
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import __version__, benches, confirm, judge, ladder, manifests, models, serving, stats
from .config import ConfigError, Workspace
from .io import append_jsonl, read_json, read_jsonl, sha256_text, stable_hash, write_json, write_jsonl
from .registry import SCORERS

RUN_ID_ALGORITHM = "run_id_v2"


def run_identity(spec: dict, protocol: str, mspec: dict, manifest_sha: str, judge_identity: str | None = None) -> str:
    ident = {"algorithm": RUN_ID_ALGORITHM, "bench": benches.run_hash(spec, protocol), "protocol": protocol,
             "model": mspec["_identity"], "manifest": manifest_sha, "scorer": spec["scorer"]}
    if judge_identity:
        ident["judge"] = judge_identity
    return stable_hash(ident)[:10]


def run_id_for(ws: Workspace, bench: str, model: str, split: str, protocol: str | None = None) -> tuple[str, dict, dict, str]:
    split = ladder.resolve(ws, bench, split)  # an alias and its rung are one run
    spec = benches.load_spec(ws, bench)
    protocol = protocol or benches.default_protocol(spec)
    if protocol not in spec["protocols"]:
        raise ConfigError(f"bench {bench}: unknown protocol {protocol!r} (have: {', '.join(spec['protocols'])})")
    mspec = models.load_spec(ws, model)
    sha = manifests.checksum(ws, bench, split)
    rid = f"{bench}-{protocol}-{model}-{split}-{run_identity(spec, protocol, mspec, sha, judge.identity(ws, spec))}"
    return rid, spec, mspec, protocol


def _split_meta(ws: Workspace, bench: str, split: str) -> dict:
    """Split name, alias, manifest version and size, so records stay unambiguous after a ladder change."""
    i = ladder.info(ws, bench, split)
    return {"split_alias": i["alias"], "split_n": i["n"], "split_capped": bool(i["capped"]),
            "split_label": i["label"], "manifest_version": i["version"]}


def metrics_of(preds: list[dict], n_total: int) -> dict:
    ok = [p for p in preds if p.get("status") == "ok"]
    k = sum(p["correct"] for p in ok)
    lo, hi = stats.wilson(k, len(ok))
    by = defaultdict(lambda: [0, 0])
    for p in ok:
        by[str(p.get("stratum"))][0] += p["correct"]
        by[str(p.get("stratum"))][1] += 1
    graded = [p["score"] for p in ok if "score" in p]
    return {"n_total": n_total, "n_scored": len(ok), "n_error": sum(p.get("status") == "error" for p in preds),
            "n_missing": n_total - len(preds), "n_unparsed": sum(p.get("parse_status") == "unparsed" for p in ok),
            "correct": k, "accuracy": (k / len(ok)) if ok else None, "ci95": [lo, hi],
            **({"mean_score": sum(graded) / len(graded)} if graded else {}),
            "n_retried": sum(p.get("attempts", 1) > 1 for p in preds),
            "by_stratum": {s: {"correct": c, "n": n, "accuracy": c / n} for s, (c, n) in sorted(by.items())}}


def _latest(path: Path) -> dict[str, dict]:
    last: dict[str, dict] = {}
    if path.exists():  # a run killed mid-append (`vexp queue cancel`) may leave a truncated last line
        for r in read_jsonl(path, tolerate_truncated_tail=True):
            last[r["sample_id"]] = r
    return last


def input_hash(prompt: str, extra: dict) -> str:
    """Hash of everything the model sees (prompt, images, system, ...): equal hash, reusable output."""
    return stable_hash({"prompt": prompt, "extra": {k: v for k, v in extra.items() if not k.startswith("_")}})[:16]


def _reusable(ws: Workspace, out: Path, model_identity: str) -> dict[str, tuple[dict, str, tuple]]:
    """Model outputs (by input_hash) from other runs of the same model identity, or adopted for it."""
    found: dict[str, tuple[dict, str, tuple]] = {}
    if not ws.runs_dir.exists():
        return found
    from .adopt import adopted_runs
    adopted = adopted_runs(ws, model_identity)  # earlier runs `vexp adopt` vouched for (served as [serve] says)
    for d in sorted(ws.runs_dir.iterdir()):
        meta_p, pred_p = d / "run.json", d / "predictions.jsonl"
        if d == out or not meta_p.exists() or not pred_p.exists():
            continue
        m = read_json(meta_p)
        if m.get("model_identity") != model_identity and m.get("run_id") not in adopted:
            continue
        for r in read_jsonl(pred_p):
            if r.get("status") == "ok" and r.get("input_hash"):
                found.setdefault(r["input_hash"], (r, m["run_id"], (m.get("scorer"), m.get("bench_spec_hash"))))
    return found


def workspace_git(ws: Workspace) -> dict:
    def git(*args):
        try:
            r = subprocess.run(["git", *args], cwd=ws.root, capture_output=True, text=True, timeout=10)
            return r.stdout.strip() if r.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            return None
    commit = git("rev-parse", "--short", "HEAD")
    status = git("status", "--porcelain", "--untracked-files=no")
    return {"commit": commit, "dirty": bool(status) if status is not None else None}


# ------------------------------------------------------------------ one run at a time

def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _lock(out: Path) -> Path:
    p = out / ".lock"
    me = {"pid": os.getpid(), "host": socket.gethostname(), "since": dt.datetime.now().isoformat(timespec="seconds")}
    for _ in range(2):
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                other = json.loads(p.read_text())
            except (OSError, ValueError):
                other = {}
            if other.get("host") == me["host"] and isinstance(other.get("pid"), int) and not _alive(other["pid"]):
                p.unlink(missing_ok=True)  # stale lock of a process that is gone
                continue
            raise ConfigError(f"{out.name} is already being run (pid {other.get('pid')} on {other.get('host')} since "
                              f"{other.get('since')}). Wait for it, or delete {p} if that process is gone.")
        with os.fdopen(fd, "w") as fh:
            json.dump(me, fh)
        return p
    raise ConfigError(f"could not lock {out.name}")


# ------------------------------------------------------------------ planning (dry run)

def plan(ws: Workspace, bench: str, model: str, split: str, protocol: str | None = None) -> dict:
    """What `run` would do, without calling any model: run id, samples done / reusable / to call."""
    split = ladder.resolve(ws, bench, split)
    rid, spec, mspec, protocol = run_id_for(ws, bench, model, split, protocol)
    out = ws.runs_dir / rid
    manifest = manifests.load(ws, bench, split)
    done = {sid for sid, r in _latest(out / "predictions.jsonl").items() if r.get("status") == "ok"}
    todo = [r for r in manifest if r["sample_id"] not in done]
    reusable = 0
    if todo:
        by_id = {s["sample_id"]: s for s in benches.load_samples(ws, spec)}
        gone = [r["sample_id"] for r in todo if r["sample_id"] not in by_id]
        if gone:
            raise ConfigError(f"{len(gone)} manifest ids are not in the data file (data changed after freeze?): {gone[:5]}")
        pool = _reusable(ws, out, mspec["_identity"])
        for row in todo:
            reusable += input_hash(*benches.render(spec, protocol, by_id[row["sample_id"]], ws)) in pool
    return {"run_id": rid, "exists": out.exists(), "n": len(manifest), "done": len(done), "reusable": reusable,
            "model_calls": len(todo) - reusable, "unconfirmed": confirm.missing(ws, bench, protocol, model, split)}


# ------------------------------------------------------------------ run

def run(ws: Workspace, bench: str, model: str, split: str, protocol: str | None = None,
        concurrency: int | None = None, log=print) -> Path:
    split = ladder.resolve(ws, bench, split)
    rid, spec, mspec, protocol = run_id_for(ws, bench, model, split, protocol)
    confirm.require(ws, bench, protocol, model, split)
    confirm.require_phase(ws, split, bench)
    jd = judge.setup(ws, spec)
    if jd:
        spec = {**spec, "_judge": jd}
    out = ws.runs_dir / rid
    out.mkdir(parents=True, exist_ok=True)
    lock = _lock(out)
    try:
        return _run(ws, rid, out, bench, model, split, protocol, spec, mspec, jd, concurrency, log)
    finally:
        lock.unlink(missing_ok=True)


def _run(ws, rid, out, bench, model, split, protocol, spec, mspec, jd, concurrency, log) -> Path:
    manifest = manifests.load(ws, bench, split)
    by_id = {s["sample_id"]: s for s in benches.load_samples(ws, spec)}
    missing = [r["sample_id"] for r in manifest if r["sample_id"] not in by_id]
    if missing:
        raise RuntimeError(f"{len(missing)} manifest ids are not in the data file (data changed after freeze?): {missing[:5]}")
    pred_path = out / "predictions.jsonl"
    latest0 = _latest(pred_path)
    done = {sid: r for sid, r in latest0.items() if r.get("status") == "ok"}
    # outputs whose scoring failed (e.g. judge down): re-score them, never call the model again
    score_failed = {sid: r for sid, r in latest0.items() if r.get("status") == "error" and r.get("stage") == "score"}
    todo = [r for r in manifest if r["sample_id"] not in done]
    reused = rescored = 0
    scorer = SCORERS[spec["scorer"]]
    answer_key = spec.get("answer_key", "answer")
    if todo:
        pool = _reusable(ws, out, mspec["_identity"])
        keep = []
        for row in todo:
            s = by_id[row["sample_id"]]
            prompt, extra = benches.render(spec, protocol, s, ws)
            ih = input_hash(prompt, extra)
            own = score_failed.get(row["sample_id"])
            hit = (own, rid, None) if own and own.get("input_hash") == ih else pool.get(ih)
            if not hit:
                keep.append(row)
                continue
            prev, src, how = hit
            rec = {k: prev[k] for k in ("prompt_hash", "input_hash", "response", "finish_reason", "usage", "model_trace",
                                        "attempts")
                   if k in prev}
            rec.update({"sample_id": s["sample_id"], "stratum": row.get("stratum"),
                        "gold": s.get(answer_key), "latency_s": 0.0, "reused_from": src})
            try:
                rec.update({**scorer(prev.get("response", ""), s, spec), "status": "ok"})
            except Exception as e:  # scoring failed (judge down): an error, retried on resume
                rec.update({"status": "error", "stage": "score", "error": f"{type(e).__name__}: {e}"})
            append_jsonl(pred_path, rec)
            if rec["status"] == "ok":
                done[row["sample_id"]] = rec
                reused += 1
                rescored += how != (spec["scorer"], spec["_hash"])
        todo = keep
    started = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    note = f" ({reused} model outputs reused" + (f", {rescored} re-scored with the current scorer" if rescored else "") + ")" if reused else ""
    log(f"[vexp] {rid}: {len(manifest)} samples, {len(done)} done{note}, {len(todo)} to run")
    call = models.build(mspec)
    sees_gold = mspec.get("kind") == "mock" or mspec.get("sees_gold") is True
    retries = int(ws.defaults.get("retries", 2))
    backoff = float(ws.defaults.get("retry_backoff_s", 2.0))
    lock = threading.Lock()
    slots = serving.slots_from_env()  # a queue job on a shared service: in-flight budget across its jobs

    def one(row: dict) -> dict:
        s = by_id[row["sample_id"]]
        prompt, extra = benches.render(spec, protocol, s, ws)
        rec = {"sample_id": s["sample_id"], "stratum": row.get("stratum"), "prompt_hash": sha256_text(prompt)[:16],
               "input_hash": input_hash(prompt, extra)}
        private = {"_sample": s, "_gold": s.get(answer_key)} if sees_gold else {"_sample": benches.public_sample(spec, s)}
        t0 = time.time()
        failures = []
        res = None
        for attempt in range(retries + 1):
            try:
                with (slots.take() if slots else contextlib.nullcontext()):
                    res = call(prompt, {**extra, **private, "_spec": spec})
                break
            except Exception as e:  # infrastructure error: retried with backoff, then recorded, never scored
                failures.append(f"{type(e).__name__}: {e}")
                tb = traceback.format_exc(limit=3)
                if attempt < retries:
                    time.sleep(min(backoff * 2 ** attempt, 30))
        rec["attempts"] = len(failures) + (res is not None)
        if failures:
            rec["failed_attempts"] = failures
        if res is None:
            rec.update({"status": "error", "error": failures[-1], "trace": tb})
        else:
            rec.update({"response": res.get("text", ""), "gold": s.get(answer_key),
                        "finish_reason": res.get("finish_reason"), "usage": res.get("usage", {})})
            if isinstance(res.get("trace"), dict):  # the model's own record of how it answered (routes, tools)
                rec["model_trace"] = res["trace"]
            try:
                rec.update({**scorer(res.get("text", ""), s, spec), "status": "ok"})
            except Exception as e:  # scoring failed (judge down): output kept, re-scored on resume
                rec.update({"status": "error", "stage": "score", "error": f"{type(e).__name__}: {e}"})
        rec["latency_s"] = round(time.time() - t0, 3)
        with lock:
            append_jsonl(pred_path, rec)
        return rec

    n = max(1, concurrency or ws.concurrency)
    errors = 0
    with ThreadPoolExecutor(max_workers=n) as ex:
        for i, f in enumerate(as_completed([ex.submit(one, r) for r in todo]), 1):
            errors += f.result()["status"] == "error"
            if i % max(1, len(todo) // 10) == 0 or i == len(todo):
                log(f"[vexp]   {i}/{len(todo)} (errors so far: {errors})")

    latest = _latest(pred_path)
    final = [latest[r["sample_id"]] for r in manifest if r["sample_id"] in latest]
    write_jsonl(pred_path, final)  # compact: one record per sample, manifest order
    prev = read_json(out / "run.json") if (out / "run.json").exists() else {}
    meta = {"run_id": rid, "run_id_algorithm": RUN_ID_ALGORITHM, "bench": bench, "protocol": protocol,
            "model": model, "split": split, **_split_meta(ws, bench, split),
            "scorer": spec["scorer"], "manifest_sha256": manifests.checksum(ws, bench, split),
            "bench_spec_hash": spec["_hash"], "bench_run_hash": benches.run_hash(spec, protocol),
            "model_identity": mspec["_identity"],
            "model_spec": {k: v for k, v in mspec.items() if not k.startswith("_")},
            "source": spec.get("source", {}), "method": spec.get("method", {}), "site": ws.site.name,
            "vexp_version": __version__, "workspace_git": workspace_git(ws),
            "confirmed": not confirm.missing(ws, bench, protocol, model, "full"),  # smoke runs record it too
            **({"judge": {"model": jd["mspec"]["name"], "identity": jd["mspec"]["_identity"]}} if jd else {}),
            "started": prev.get("started", started),
            "finished": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "concurrency": n, "metrics": metrics_of(final, len(manifest))}
    write_json(out / "run.json", meta)
    m = meta["metrics"]
    acc = "n/a" if m["accuracy"] is None else f"{m['accuracy']:.3f} [{m['ci95'][0]:.3f}, {m['ci95'][1]:.3f}]"
    ms = f"  mean score {m['mean_score']:.3f}" if "mean_score" in m else ""
    log(f"[vexp] done {rid}: acc {acc}{ms}  scored {m['n_scored']}/{m['n_total']}  errors {m['n_error']}")
    return out
