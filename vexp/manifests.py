"""Frozen manifests: `<workspace>/manifests/<bench>/` holds one JSONL of sample ids per split, a
`report.json` (algorithm, seed, keys, stratum counts, source) and `SHA256SUMS`.

Manifests live in the workspace (git) because they are the experiment's identity: anyone who checks
out the workspace evaluates exactly the same questions. Freezing again requires --force, and the
old checksums are printed so the change is visible in the diff.
"""
from __future__ import annotations

import hashlib

from pathlib import Path

from . import benches, splits
from .config import ConfigError, Workspace
from .io import read_json, read_jsonl, sha256_file, write_json, write_jsonl

SPLIT_ORDER = ("smoke", "quick", "standard", "validation", "holdout", "full")


def manifest_dir(ws: Workspace, bench: str) -> Path:
    return ws.manifests_dir / bench


def freeze(ws: Workspace, bench: str, force: bool = False, seed: int | None = None) -> dict:
    spec = benches.load_spec(ws, bench)
    d = manifest_dir(ws, bench)
    if (d / "SHA256SUMS").exists() and not force:
        raise ConfigError(f"manifests/{bench} is already frozen; pass --force to rebuild (changes every later comparison)")
    samples = benches.load_samples(ws, spec)
    seed = int(spec.get("seed", ws.seed)) if seed is None else seed  # --seed > bench `seed` > workspace default
    samples, capped = cap_per_group(samples, spec.get("group_key"), spec.get("max_per_group"), seed)
    budgets = dict(spec.get("budgets", ws.budgets))
    holdout = int(spec.get("holdout", ws.holdout))
    out, report = splits.make_ladder(samples, budgets, holdout, seed, spec.get("stratum_key"),
                                     spec.get("group_key"), spec.get("balance_key"))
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


def splits_of(ws: Workspace, bench: str) -> list[str]:
    d = manifest_dir(ws, bench)
    have = {p.stem for p in d.glob("*.jsonl")}
    return [s for s in SPLIT_ORDER if s in have] + sorted(have - set(SPLIT_ORDER))


def load(ws: Workspace, bench: str, split: str) -> list[dict]:
    p = manifest_dir(ws, bench) / f"{split}.jsonl"
    if not p.exists():
        hint = f"run `vexp freeze {bench}` first" if not splits_of(ws, bench) else f"have: {', '.join(splits_of(ws, bench))}"
        raise ConfigError(f"no manifest {bench}:{split} ({hint})")
    return read_jsonl(p)


def checksum(ws: Workspace, bench: str, split: str) -> str:
    return sha256_file(manifest_dir(ws, bench) / f"{split}.jsonl")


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
        probs += [f"manifests/{bench}: {p}" for p in splits.check_ladder(rows)]
    return probs


def report(ws: Workspace, bench: str) -> dict:
    return read_json(manifest_dir(ws, bench) / "report.json")
