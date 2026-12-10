"""Sample ladders: fixed, stratified, nested budgets drawn from one benchmark pool.

    smoke ⊂ quick ⊂ standard ⊂ validation      (+ a disjoint holdout, + the full pool)

Algorithm `ladder_v1` (deterministic for a given pool, seed and keys):
1. Group samples by `group_key` (default: each sample is its own group) so the questions of one
   image / passage / item stay together; a group's stratum is that of its first sample.
2. Inside each stratum, sort groups by id, then shuffle them with random.Random(seed).
3. Interleave strata: repeatedly append the next group of the stratum whose sample count is
   furthest below its proportional target; ties -> stratum name.
4. A budget of N samples is the first N samples of this order, so every smaller budget is a prefix
   of every larger one (nesting holds by construction) and every prefix stays close to the pool's
   stratum shares.
5. Holdout = the next samples after the largest budget, skipping every group the largest budget
   touched (group-disjoint from all budgets). Use it once, to confirm what you found on the ladder.

Option `balance_key` (`ladder_v2`, e.g. balance_key = "answer"): steps 3-4 become one greedy rule
that keeps BOTH the stratum shares and the shares of the balance value (e.g. the gold option
letter) in every prefix, so a small budget does not create an answer-position prior.

Only dataset labels are used, never model results: a ladder can be built for a benchmark released
yesterday. A budget larger than the pool takes the whole pool; the shortfall is reported, never
filled by re-sampling.
"""
from __future__ import annotations

import random
from collections import Counter, defaultdict

BUDGET_ORDER = ("smoke", "quick", "standard", "validation")


def _gid(s: dict, group_key: str | None) -> str:
    return str(s[group_key]) if group_key else str(s["sample_id"])


def _balance_value(s: dict, key: str):
    v = s.get(key)
    return "_none" if v is None else str(v)


def ladder_order(samples: list[dict], seed: int, stratum_key: str | None = None,
                 group_key: str | None = None, balance_key: str | None = None) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for s in sorted(samples, key=lambda s: str(s["sample_id"])):
        groups[_gid(s, group_key)].append(s)
    by_stratum: dict[str, list[str]] = defaultdict(list)
    for gid in sorted(groups):
        by_stratum[str(groups[gid][0].get(stratum_key)) if stratum_key else "_all"].append(gid)
    rng = random.Random(seed)
    for k in sorted(by_stratum):
        rng.shuffle(by_stratum[k])
    total = sum(len(v) for v in groups.values())
    if not total:
        return []
    if balance_key:
        return _balanced_order(groups, by_stratum, total, balance_key, stratum_key)
    share = {k: sum(len(groups[g]) for g in v) / total for k, v in by_stratum.items()}
    names = sorted(by_stratum)
    taken = {k: 0 for k in names}
    nxt = {k: 0 for k in names}
    order: list[dict] = []
    while len(order) < total:
        live = [k for k in names if nxt[k] < len(by_stratum[k])]
        n = len(order) + 1
        k = max(live, key=lambda k: (share[k] * n - taken[k], -names.index(k)))
        g = groups[by_stratum[k][nxt[k]]]
        nxt[k] += 1
        taken[k] += len(g)
        order.extend(g)
    return order


def _balanced_order(groups, by_stratum, total, balance_key, stratum_key) -> list[dict]:
    """ladder_v2: among the next unused group of every (stratum, balance value) signature, take the
    one that leaves the prefix closest to the pool shares on both axes (per-sample counts)."""
    sig_of = {}
    for gs in by_stratum.values():
        for g in gs:
            sig_of[g] = tuple(sorted((str(x.get(stratum_key)) if stratum_key else "_all",
                                      _balance_value(x, balance_key)) for x in groups[g]))
    sshare: dict = defaultdict(float)
    vshare: dict = defaultdict(float)
    for sig in sig_of.values():
        for t, v in sig:
            sshare[t] += 1 / total
            vshare[v] += 1 / total
    rank, buckets = {}, defaultdict(list)
    for k in sorted(by_stratum):
        for i, g in enumerate(by_stratum[k]):
            rank[g] = (i, k)
    for g in sorted(sig_of, key=lambda g: rank[g]):
        buckets[sig_of[g]].append(g)
    pos = {sig: 0 for sig in buckets}
    staken: Counter = Counter()
    vtaken: Counter = Counter()
    order: list[dict] = []
    while len(order) < total:
        def score(sig):
            m = len(order) + len(sig)
            st, vt = Counter(staken), Counter(vtaken)
            for t, v in sig:
                st[t] += 1
                vt[v] += 1
            dev = sum((st[k] - sshare[k] * m) ** 2 for k in sshare) + sum((vt[k] - vshare[k] * m) ** 2 for k in vshare)
            return (dev / m, rank[buckets[sig][pos[sig]]], sig)
        live = [sig for sig in buckets if pos[sig] < len(buckets[sig])]
        sig = min(live, key=score)
        g = buckets[sig][pos[sig]]
        pos[sig] += 1
        for t, v in sig:
            staken[t] += 1
            vtaken[v] += 1
        order.extend(groups[g])
    return order


def _budget_names(budgets: dict) -> list[str]:
    names = [b for b in BUDGET_ORDER if b in budgets] + sorted(
        (b for b in budgets if b not in BUDGET_ORDER), key=lambda b: (budgets[b], b))  # n4, n64, ... by size
    sizes = [budgets[b] for b in names]
    if sizes != sorted(sizes):
        raise ValueError(f"budgets must grow in order {names}: {sizes}")
    return names


def make_ladder(samples: list[dict], budgets: dict, holdout: int, seed: int, stratum_key: str | None = None,
                group_key: str | None = None, balance_key: str | None = None,
                reserve_holdout: bool = False) -> tuple[dict[str, list[dict]], dict]:
    """Return ({split: manifest rows}, report). Pass only scorable samples.

    `reserve_holdout` (rung policy `rungs_v2`, size-named budgets): every rung is capped at the pool
    minus the holdout, so a small pool still keeps its holdout; a capped rung is the whole rest."""
    order = ladder_order(samples, seed, stratum_key, group_key, balance_key)
    requested = dict(budgets)
    if reserve_holdout:
        budgets = {b: min(n, max(0, len(order) - holdout)) for b, n in budgets.items()}
    rank = {s["sample_id"]: i for i, s in enumerate(order)}

    def row(s, r):
        return {"sample_id": s["sample_id"], "group": _gid(s, group_key),
                "stratum": s.get(stratum_key) if stratum_key else None, "rank": r}

    names = _budget_names(budgets)
    out: dict[str, list[dict]] = {b: [row(s, rank[s["sample_id"]]) for s in order[: budgets[b]]] for b in names}
    largest = out[names[-1]] if names else []
    used = {r["group"] for r in largest}
    rest = [s for s in order[len(largest):] if _gid(s, group_key) not in used]
    out["holdout"] = [row(s, rank[s["sample_id"]]) for s in rest[:holdout]]
    out["full"] = [row(s, None) for s in sorted(samples, key=lambda s: str(s["sample_id"]))]
    report: dict = {"algorithm": "ladder_v2" if balance_key else "ladder_v1", "seed": seed, "stratum_key": stratum_key,
                    "group_key": group_key, "balance_key": balance_key, "pool": len(order), "splits": {}}
    for split, rows in out.items():
        req = requested.get(split, holdout if split == "holdout" else None)
        strata = Counter(str(r["stratum"]) for r in rows)
        report["splits"][split] = {"requested": req, "actual": len(rows),
                                   "shortfall": (req - len(rows)) if req and len(rows) < req else 0,
                                   "by_stratum": dict(sorted(strata.items()))}
    return out, report


def check_ladder(splits: dict[str, list[dict]]) -> list[str]:
    """Nesting / disjointness problems (empty list = fine)."""
    probs = []
    names = [b for b in BUDGET_ORDER if b in splits] + sorted(
        (b for b in splits if b not in BUDGET_ORDER and b not in ("holdout", "full")), key=lambda b: (len(splits[b]), b))
    for a, b in zip(names, names[1:]):
        ia = [r["sample_id"] for r in splits[a]]
        ib = [r["sample_id"] for r in splits[b]]
        if ib[: len(ia)] != ia:
            probs.append(f"{a} is not a prefix of {b}")
    if "holdout" in splits and names:
        hg = {r["group"] for r in splits["holdout"]}
        bg = {r["group"] for r in splits[names[-1]]}
        if hg & bg:
            probs.append(f"holdout shares {len(hg & bg)} group(s) with {names[-1]}")
    return probs
