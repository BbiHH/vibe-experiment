"""Run one (bench, protocol, model, split) and score it.

Output: `<storage>/runs/<run_id>/`
    predictions.jsonl   one record per sample (prompt hash, response, parsed, correct, status)
    run.json            settings, identity hashes, metrics, timing

run_id = <bench>-<protocol>-<model>-<split>-<hash>, where the hash covers everything that changes
outputs (bench spec, protocol, model identity, manifest checksum, scorer) and nothing that does not
(concurrency, timeouts). Running the same command again resumes: finished samples are kept,
infrastructure errors are retried. Errors are never scored; they are counted and reported.

Model outputs are reused, never paid for twice: before calling the model, vexp looks for an earlier
answer from the same model identity to the exact same input (rendered prompt + images + system,
`input_hash`) in any run of the workspace, and re-scores it with the current scorer, with
`reused_from` set. So climbing the ladder runs only the new samples (`standard` after `quick` runs
32, not 64), and changing a parser, scorer or answer key costs no model calls at all.
"""
from __future__ import annotations

import datetime as dt
import threading
import time
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import __version__, benches, judge, manifests, models, stats
from .config import Workspace
from .io import append_jsonl, read_json, read_jsonl, sha256_text, stable_hash, write_json, write_jsonl
from .registry import SCORERS


def run_identity(spec: dict, protocol: str, mspec: dict, manifest_sha: str, judge_identity: str | None = None) -> str:
    ident = {"bench": spec["_hash"], "protocol": protocol, "model": mspec["_identity"],
             "manifest": manifest_sha, "scorer": spec["scorer"]}
    if judge_identity:  # only benches with a [judge]: run ids of every other bench are unchanged
        ident["judge"] = judge_identity
    return stable_hash(ident)[:10]


def run_id_for(ws: Workspace, bench: str, model: str, split: str, protocol: str | None = None) -> tuple[str, dict, dict, str]:
    spec = benches.load_spec(ws, bench)
    protocol = protocol or benches.default_protocol(spec)
    mspec = models.load_spec(ws, model)
    sha = manifests.checksum(ws, bench, split)
    rid = f"{bench}-{protocol}-{model}-{split}-{run_identity(spec, protocol, mspec, sha, judge.identity(ws, spec))}"
    return rid, spec, mspec, protocol


def metrics_of(preds: list[dict], n_total: int) -> dict:
    ok = [p for p in preds if p.get("status") == "ok"]
    k = sum(p["correct"] for p in ok)
    lo, hi = stats.wilson(k, len(ok))
    by = defaultdict(lambda: [0, 0])
    for p in ok:
        by[str(p.get("stratum"))][0] += p["correct"]
        by[str(p.get("stratum"))][1] += 1
    return {"n_total": n_total, "n_scored": len(ok), "n_error": sum(p.get("status") == "error" for p in preds),
            "n_missing": n_total - len(preds), "n_unparsed": sum(p.get("parse_status") == "unparsed" for p in ok),
            "correct": k, "accuracy": (k / len(ok)) if ok else None, "ci95": [lo, hi],
            **({"mean_score": sum(p["score"] for p in ok if "score" in p) / sum("score" in p for p in ok)}
               if any("score" in p for p in ok) else {}),
            "by_stratum": {s: {"correct": c, "n": n, "accuracy": c / n} for s, (c, n) in sorted(by.items())}}


def _latest(path: Path) -> dict[str, dict]:
    last: dict[str, dict] = {}
    if path.exists():
        for r in read_jsonl(path):
            last[r["sample_id"]] = r
    return last


def input_hash(prompt: str, extra: dict) -> str:
    """Hash of everything the model sees (prompt, images, system, ...): equal hash, reusable output."""
    return stable_hash({"prompt": prompt, "extra": {k: v for k, v in extra.items() if not k.startswith("_")}})[:16]


def _reusable(ws: Workspace, out: Path, model_identity: str) -> dict[str, tuple[dict, str, tuple]]:
    """Model outputs (by input_hash) from other runs of the same model identity."""
    found: dict[str, tuple[dict, str, tuple]] = {}
    if not ws.runs_dir.exists():
        return found
    for d in sorted(ws.runs_dir.iterdir()):
        meta_p, pred_p = d / "run.json", d / "predictions.jsonl"
        if d == out or not meta_p.exists() or not pred_p.exists():
            continue
        m = read_json(meta_p)
        if m.get("model_identity") != model_identity:
            continue
        for r in read_jsonl(pred_p):
            if r.get("status") == "ok" and r.get("input_hash"):
                found.setdefault(r["input_hash"], (r, m["run_id"], (m.get("scorer"), m.get("bench_spec_hash"))))
    return found


def run(ws: Workspace, bench: str, model: str, split: str, protocol: str | None = None,
        concurrency: int | None = None, log=print) -> Path:
    rid, spec, mspec, protocol = run_id_for(ws, bench, model, split, protocol)
    jd = judge.setup(ws, spec)
    if jd:
        spec = {**spec, "_judge": jd}
    out = ws.runs_dir / rid
    out.mkdir(parents=True, exist_ok=True)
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
            rec = {k: prev[k] for k in ("prompt_hash", "input_hash", "status", "response", "finish_reason", "usage")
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
    lock = threading.Lock()

    def one(row: dict) -> dict:
        s = by_id[row["sample_id"]]
        prompt, extra = benches.render(spec, protocol, s, ws)
        rec = {"sample_id": s["sample_id"], "stratum": row.get("stratum"), "prompt_hash": sha256_text(prompt)[:16],
               "input_hash": input_hash(prompt, extra)}
        t0 = time.time()
        try:
            res = call(prompt, {**extra, "_sample": s, "_gold": s.get(answer_key), "_spec": spec})
        except Exception as e:  # infrastructure error: recorded, retried on resume, never scored
            rec.update({"status": "error", "error": f"{type(e).__name__}: {e}",
                        "trace": traceback.format_exc(limit=3)})
        else:
            rec.update({"response": res.get("text", ""), "gold": s.get(answer_key),
                        "finish_reason": res.get("finish_reason"), "usage": res.get("usage", {})})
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
    meta = {"run_id": rid, "bench": bench, "protocol": protocol, "model": model, "split": split,
            "scorer": spec["scorer"], "manifest_sha256": manifests.checksum(ws, bench, split),
            "bench_spec_hash": spec["_hash"], "model_identity": mspec["_identity"],
            "model_spec": {k: v for k, v in mspec.items() if not k.startswith("_")},
            "source": spec.get("source", {}), "site": ws.site.name, "vexp_version": __version__,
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
