"""Frozen manifests: `<workspace>/manifests/<bench>/` holds one JSONL of sample ids per split, a
`report.json` (algorithm, seed, keys, stratum counts, source) and `SHA256SUMS`.

Manifests live in the workspace (git) because they are the experiment's identity: anyone who checks
out the workspace evaluates exactly the same questions. Freezing again requires --force, and the
old checksums are printed so the change is visible in the diff.

Adopting existing splits: a bench spec may set `manifests = "<dir in the workspace>"`, a directory
that already holds one `<split>.jsonl` per split (rows with `sample_id`), e.g. sample sets frozen by
an older tool. `vexp freeze <bench> --adopt` checks their nesting and writes `SHA256SUMS` and
`report.json` there without drawing anything, so the same questions stay in use. Such a bench is
never re-drawn (`freeze` without `--adopt` refuses). Key absent: nothing changes.

Versions: the directory above (flat, or the adopted one) is version `v1`. `vexp freeze --extend
<bench>` writes `manifests/<bench>/v2/` (then v3, ...) and points `manifests/<bench>/CURRENT` at it;
the new version keeps every sample of the old rungs as the prefix of the new nested rungs, draws only
from what neither the old rungs nor the holdout touch, and copies the holdout unchanged
(`extend_v1`). A version directory is never modified after it is written; runs record the version
they used, so their manifest check keeps reading their own version.
"""
from __future__ import annotations

import hashlib
import re
import tomllib

from pathlib import Path

from . import benches, ladder, splits
from .config import ConfigError, Workspace
from .io import read_json, read_jsonl, sha256_file, write_json, write_jsonl

SPLIT_ORDER = ("smoke", "quick", "standard", "validation", "holdout", "full")


def _base_dir(ws: Workspace, bench: str) -> Path:
    own = _adopted_dir(ws, bench)
    return own if own is not None else ws.manifests_dir / bench


def current_version(ws: Workspace, bench: str) -> str:
    p = ws.manifests_dir / bench / "CURRENT"
    return p.read_text().strip() if p.exists() else "v1"


def versions(ws: Workspace, bench: str) -> list[str]:
    d = ws.manifests_dir / bench
    more = sorted((p.name for p in d.glob("v*") if p.is_dir() and re.fullmatch(r"v\d+", p.name)),
                  key=lambda v: int(v[1:])) if d.is_dir() else []
    return ["v1", *[v for v in more if v != "v1"]]


def version_dir(ws: Workspace, bench: str, version: str | None = None) -> Path:
    v = version or current_version(ws, bench)
    if v == "v1":
        return _base_dir(ws, bench)
    if not re.fullmatch(r"v\d+", v):
        raise ConfigError(f"bad manifest version {v!r}")
    return ws.manifests_dir / bench / v


def manifest_dir(ws: Workspace, bench: str) -> Path:
    """The current version's directory."""
    return version_dir(ws, bench)


def _adopted_dir(ws: Workspace, bench: str) -> Path | None:
    """The bench spec's `manifests` directory, if it sets one (read without loading plugins)."""
    p = ws.path("benches", f"{bench}.toml")
    if not p.exists():
        return None
    rel = tomllib.loads(p.read_text()).get("manifests")
    return ws.path(rel) if rel else None


def _with_groups(rows: dict[str, list[dict]], group_key: str | None) -> dict[str, list[dict]]:
    """Adopted rows may lack vexp's `group` field: take it from the spec's group_key, else sample_id."""
    def g(r):
        return r.get("group") or (r.get(group_key) if group_key else None) or r["sample_id"]
    return {s: [{**r, "group": g(r)} for r in rs] for s, rs in rows.items()}


def adopt(ws: Workspace, bench: str, force: bool = False) -> dict:
    spec = benches.load_spec(ws, bench)
    d = _adopted_dir(ws, bench)
    if d is None:
        raise ConfigError(f"benches/{bench}.toml has no `manifests` directory to adopt")
    if (d / "SHA256SUMS").exists() and not force:
        raise ConfigError(f"{d} is already adopted; pass --force to re-check and rewrite its SHA256SUMS")
    rows = {s: read_jsonl(d / f"{s}.jsonl") for s in splits_of(ws, bench)}
    if not rows:
        raise ConfigError(f"{d}: no <split>.jsonl files to adopt")
    probs = splits.check_ladder(_with_groups(rows, spec.get("group_key")))
    if probs:
        raise ConfigError(f"{d}: cannot adopt: {'; '.join(probs)}")
    rep = {"bench": bench, "algorithm": "adopted", "adopted_from": str(d.relative_to(ws.root)),
           "seed": next((r.get("seed") for rs in rows.values() for r in rs if "seed" in r), None),
           "pool": len(rows.get("full", [])) or None, "source": spec.get("source", {}), "data": spec["data"],
           "spec_hash": spec["_hash"], "splits": {}}
    for s, rs in rows.items():
        by: dict[str, int] = {}
        for r in rs:
            k = str(r.get("stratum"))
            by[k] = by.get(k, 0) + 1
        rep["splits"][s] = {"actual": len(rs), "shortfall": 0, "by_stratum": by}
    write_json(d / "report.json", rep)
    sums = {f"{s}.jsonl": sha256_file(d / f"{s}.jsonl") for s in rows}
    (d / "SHA256SUMS").write_text("".join(f"{h}  {n}\n" for n, h in sorted(sums.items())))
    return rep


def freeze(ws: Workspace, bench: str, force: bool = False, seed: int | None = None) -> dict:
    spec = benches.load_spec(ws, bench)
    if spec.get("manifests"):
        raise ConfigError(f"bench {bench} uses existing splits in {spec['manifests']}; it is never re-drawn "
                          f"(`vexp freeze {bench} --adopt` checks them and writes SHA256SUMS)")
    d = manifest_dir(ws, bench)
    if current_version(ws, bench) != "v1":
        raise ConfigError(f"manifests/{bench} has extended versions ({', '.join(versions(ws, bench))}); "
                          f"versions are never rewritten: `vexp freeze --extend {bench}` adds the next one")
    if (d / "SHA256SUMS").exists() and not force:
        raise ConfigError(f"manifests/{bench} is already frozen; pass --force to rebuild (changes every later comparison)")
    samples = benches.load_samples(ws, spec)
    seed = int(spec.get("seed", ws.seed)) if seed is None else seed  # --seed > bench `seed` > workspace default
    samples, capped = cap_per_group(samples, spec.get("group_key"), spec.get("max_per_group"), seed)
    raw = ladder.raw_budgets(ws, spec)
    budgets = ladder.parse_budgets(raw)
    holdout = int(spec.get("holdout", ws.holdout))
    out, report = splits.make_ladder(samples, budgets, holdout, seed, spec.get("stratum_key"),
                                     spec.get("group_key"), spec.get("balance_key"),
                                     reserve_holdout=ladder.size_named(raw))
    if ladder.size_named(raw):
        report["rung_policy"] = "rungs_v2"
        report["rungs"] = _rung_records(raw, report)
    probs = splits.check_ladder(out)
    if probs:
        raise RuntimeError(f"ladder self-check failed: {probs}")
    d.mkdir(parents=True, exist_ok=True)
    for split, rows in out.items():
        write_jsonl(d / f"{split}.jsonl", rows)
    report.update({"bench": bench, "source": spec.get("source", {}), "data": spec["data"], "spec_hash": spec["_hash"]})
    if capped:
        report["group_cap"] = {"max_per_group": spec["max_per_group"], "excluded": capped}
    write_json(d / "report.json", report)
    sums = {f"{s}.jsonl": sha256_file(d / f"{s}.jsonl") for s in out}
    (d / "SHA256SUMS").write_text("".join(f"{h}  {n}\n" for n, h in sorted(sums.items())))
    return report


def cap_per_group(samples: list[dict], group_key: str | None, k: int | None, seed: int) -> tuple[list[dict], int]:
    """Bench option `max_per_group`: keep at most k samples per group (e.g. one image carrying dozens
    of questions), chosen by sha256(seed:sample_id), so a 32-sample rung is not a handful of images.
    Applied before the ladder is drawn; the number excluded goes into report.json.
    Ported from binbench minibench/benches/standard.py @7320e2a (cap_per_group)."""
    if not k:
        return samples, 0
    if not group_key:
        raise ConfigError("max_per_group needs a group_key")
    by: dict[str, list[dict]] = {}
    for s in samples:
        by.setdefault(str(s.get(group_key)), []).append(s)
    keep = set()
    for grp in by.values():
        grp = sorted(grp, key=lambda s: hashlib.sha256(f"{seed}:{s['sample_id']}".encode()).hexdigest())
        keep.update(s["sample_id"] for s in grp[:int(k)])
    return [s for s in samples if s["sample_id"] in keep], len(samples) - len(keep)


def _rung_records(raw, report: dict) -> list[dict]:
    out = []
    for r in ladder.plan(raw):
        sp = report["splits"].get(r["name"], {})
        out.append({**r, "n": sp.get("actual"), "capped": bool(sp.get("shortfall"))})
    return out


def splits_of(ws: Workspace, bench: str, version: str | None = None) -> list[str]:
    d = version_dir(ws, bench, version)
    have = {p.stem for p in d.glob("*.jsonl")}
    rungs = [r["name"] for r in ladder.rungs(ws, bench, version)] if have else []
    return [s for s in rungs if s in have] + [s for s in SPLIT_ORDER if s in have and s not in rungs] + \
        sorted(have - set(SPLIT_ORDER) - set(rungs))


def load(ws: Workspace, bench: str, split: str, version: str | None = None) -> list[dict]:
    p = version_dir(ws, bench, version) / f"{split}.jsonl"
    if not p.exists():
        have = splits_of(ws, bench, version)
        hint = f"run `vexp freeze {bench}` first" if not have else f"have: {', '.join(have)}"
        raise ConfigError(f"no manifest {bench}:{split} ({hint})")
    return read_jsonl(p)


def checksum(ws: Workspace, bench: str, split: str, version: str | None = None) -> str:
    return sha256_file(version_dir(ws, bench, version) / f"{split}.jsonl")


def verify(ws: Workspace, bench: str) -> list[str]:
    """Problems with a frozen manifest directory (empty = fine)."""
    d = manifest_dir(ws, bench)
    f = d / "SHA256SUMS"
    if not f.exists():
        return [f"manifests/{bench}: not frozen"]
    probs = []
    for line in f.read_text().splitlines():
        h, name = line.split(None, 1)
        p = d / name.strip()
        if not p.exists():
            probs.append(f"manifests/{bench}/{name}: missing")
        elif sha256_file(p) != h:
            probs.append(f"manifests/{bench}/{name}: checksum mismatch (edited after freeze?)")
    if not probs:
        rows = {s: read_jsonl(d / f"{s}.jsonl") for s in splits_of(ws, bench)}
        if _adopted_dir(ws, bench) is not None or current_version(ws, bench) != "v1":
            rows = _with_groups(rows, benches.load_spec(ws, bench).get("group_key"))
        probs += [f"manifests/{bench}: {p}" for p in splits.check_ladder(rows)]
    return probs


def report(ws: Workspace, bench: str) -> dict:
    return read_json(manifest_dir(ws, bench) / "report.json")


# ------------------------------------------------------------------ extend (a new version)

def extend(ws: Workspace, bench: str) -> dict:
    """Write the next manifest version with the current budgets, keeping every old sample as the prefix
    of the new nested rungs (`extend_v1`). The old version is not touched."""
    spec = benches.load_spec(ws, bench)
    cur = current_version(ws, bench)
    d0 = version_dir(ws, bench, cur)
    probs = verify(ws, bench)
    if probs:
        raise ConfigError(f"cannot extend {bench} {cur}: {'; '.join(probs)}")
    old_rungs = ladder.rungs(ws, bench, cur)
    if not old_rungs:
        raise ConfigError(f"{bench} {cur} has no rungs to extend")
    rows0 = {s: read_jsonl(d0 / f"{s}.jsonl") for s in splits_of(ws, bench, cur)}
    largest = rows0[old_rungs[-1]["name"]]
    hold = rows0.get("holdout", [])
    rep0 = read_json(d0 / "report.json") if (d0 / "report.json").exists() else {}
    meta = read_json(d0 / "manifest_meta.json") if (d0 / "manifest_meta.json").exists() else {}
    key = {k: spec.get(k) or rep0.get(k) or meta.get(k) for k in ("stratum_key", "group_key", "balance_key")}
    seed = int(spec.get("seed", rep0.get("seed") if rep0.get("seed") is not None else meta.get("seed", ws.seed)))
    raw = ladder.raw_budgets(ws, spec)
    budgets = ladder.parse_budgets(raw)
    if max(budgets.values()) < len(largest):
        raise ConfigError(f"the largest new rung ({max(budgets.values())}) is smaller than {cur}'s largest "
                          f"({len(largest)}): extending never drops samples")
    samples = benches.load_samples(ws, spec)
    samples, _ = cap_per_group(samples, key["group_key"], spec.get("max_per_group"), seed)
    by_id = {s["sample_id"]: s for s in samples}
    gone = [r["sample_id"] for r in largest + hold if r["sample_id"] not in by_id]
    if gone:
        raise ConfigError(f"{len(gone)} sample(s) of {cur} are not in the data any more: {gone[:5]}")

    def gid(sid):
        s = by_id[sid]
        return str(s[key["group_key"]]) if key["group_key"] else str(sid)

    taken = {r["sample_id"] for r in largest + hold}
    used_groups = {gid(r["sample_id"]) for r in largest + hold}
    rest = [s for s in samples if s["sample_id"] not in taken and gid(s["sample_id"]) not in used_groups]
    new = splits.ladder_order(rest, seed, key["stratum_key"], key["group_key"], key["balance_key"])
    base_rank = 1 + max((r.get("rank") or 0 for r in largest), default=-1)
    largest = [{**r, "group": r.get("group") or gid(r["sample_id"])} for r in largest]  # same samples, group filled in
    hold = [{**r, "group": r.get("group") or gid(r["sample_id"])} for r in hold]
    order = list(largest) + [{"sample_id": s["sample_id"], "group": gid(s["sample_id"]),
                              "stratum": s.get(key["stratum_key"]) if key["stratum_key"] else None, "rank": base_rank + i}
                             for i, s in enumerate(new)]
    out = {name: order[:n] for name, n in budgets.items()}
    for r in old_rungs:  # every old rung is the prefix of every new rung at least as large
        ids = [x["sample_id"] for x in rows0[r["name"]]]
        for name, rows in out.items():
            if len(rows) >= len(ids) and [x["sample_id"] for x in rows[:len(ids)]] != ids:
                raise RuntimeError(f"extend self-check: {cur}:{r['name']} is not a prefix of {name}")
    out["holdout"] = hold
    out["full"] = rows0.get("full") or [{"sample_id": s["sample_id"], "group": gid(s["sample_id"]),
                                         "stratum": s.get(key["stratum_key"]) if key["stratum_key"] else None,
                                         "rank": None} for s in sorted(samples, key=lambda s: str(s["sample_id"]))]
    probs = splits.check_ladder(_with_groups(out, key["group_key"]))
    if probs:
        raise RuntimeError(f"extend self-check failed: {probs}")
    nxt = f"v{max(int(v[1:]) for v in versions(ws, bench)) + 1}"
    d = ws.manifests_dir / bench / nxt
    d.mkdir(parents=True, exist_ok=False)
    for split, rows in out.items():
        write_jsonl(d / f"{split}.jsonl", rows)
    report = {"bench": bench, "algorithm": "extend_v1", "base_algorithm": (meta.get("algorithm") if rep0.get("algorithm") in (None, "adopted") else rep0["algorithm"])
              or rep0.get("algorithm"),
              "rung_policy": "rungs_v2" if ladder.size_named(raw) else "rungs_v1", "seed": seed, **key,
              "pool": len(samples), "parent": {"version": cur, "dir": str(d0.relative_to(ws.root)) if d0.is_relative_to(ws.root) else str(d0),
                                               "sha256sums": (d0 / "SHA256SUMS").read_text()},
              "kept_from_parent": len(largest), "drawn": max(0, max(len(r) for n, r in out.items() if n in budgets) - len(largest)),
              "source": spec.get("source", {}), "data": spec["data"], "spec_hash": spec["_hash"], "splits": {}}
    for split, rows in out.items():
        req = budgets.get(split, len(hold) if split == "holdout" else None)
        by: dict[str, int] = {}
        for r in rows:
            by[str(r.get("stratum"))] = by.get(str(r.get("stratum")), 0) + 1
        report["splits"][split] = {"requested": req, "actual": len(rows),
                                   "shortfall": (req - len(rows)) if req and len(rows) < req else 0,
                                   "by_stratum": dict(sorted(by.items()))}
    report["rungs"] = _rung_records(raw, report)
    write_json(d / "report.json", report)
    sums = {f"{s}.jsonl": sha256_file(d / f"{s}.jsonl") for s in out}
    (d / "SHA256SUMS").write_text("".join(f"{h}  {n}\n" for n, h in sorted(sums.items())))
    (ws.manifests_dir / bench / "CURRENT").write_text(nxt + "\n")
    return {**report, "version": nxt}
