"""Ladder rungs: names, aliases, ranks, capped rungs and split resolution.

Two ways to configure the rungs (`[defaults] budgets`, or a bench's own `budgets`):

    budgets = [4, 64, 256, 512]                     # size-named (rungs_v2): n4, n64, n256, n512
    budgets = { smoke = 4, quick = 32, ... }        # named (rungs_v1, the original form)

Size-named rungs get the aliases smoke, quick, standard, validation by rank (smallest first); a fifth
or later rung has no alias. Named rungs keep their names, which are their own aliases. Wherever a
split is taken (run, queue add, table / runs filters, run refs in compare / show / cases, budgets),
a rung's name and its alias are the same split, and both resolve to one canonical name, so they make
one run id. Rules about rungs go by rank, never by literal name: `smoke` (rank 1) needs no
confirmation; `validation` (rank 4), every larger rung, `holdout` and `full` are results-grade.

Size-named rungs are capped at the pool minus the holdout (`rungs_v2`): a rung that asks for more is
the whole non-holdout pool, displayed as `all (N)`, and every capped rung resolves to the first capped
one (the same samples, so the same run).
"""
from __future__ import annotations

from .config import ConfigError, Workspace

ALIASES = ("smoke", "quick", "standard", "validation")
SPECIAL = ("holdout", "full")
RESULTS_RANK = ALIASES.index("validation") + 1


def size_named(raw) -> bool:
    return isinstance(raw, (list, tuple))


def parse_budgets(raw) -> dict[str, int]:
    """{rung name: requested size}, smallest first."""
    if size_named(raw):
        sizes = sorted({int(x) for x in raw})
        if not sizes or sizes[0] <= 0:
            raise ConfigError(f"budgets must be positive sizes: {raw}")
        return {f"n{n}": n for n in sizes}
    return {k: int(v) for k, v in dict(raw).items()}


def ordered(budgets: dict[str, int]) -> list[str]:
    return sorted(budgets, key=lambda n: (budgets[n], ALIASES.index(n) if n in ALIASES else len(ALIASES), n))


def plan(raw) -> list[dict]:
    """Rungs a budgets setting asks for: name, alias, rank, requested size."""
    b = parse_budgets(raw)
    out = []
    for i, n in enumerate(ordered(b)):
        alias = (ALIASES[i] if i < len(ALIASES) else None) if size_named(raw) else (n if n in ALIASES else None)
        out.append({"name": n, "alias": alias, "rank": i + 1, "requested": b[n]})
    return out


def raw_budgets(ws: Workspace, spec: dict | None = None):
    if spec and "budgets" in spec:
        return spec["budgets"]
    return ws.defaults.get("budgets", ws.budgets)


# ------------------------------------------------------------------ frozen rungs of a bench

def rungs(ws: Workspace, bench: str, version: str | None = None) -> list[dict]:
    """The frozen rungs (smallest first): name, alias, rank, requested, n, capped."""
    from . import manifests
    d = manifests.version_dir(ws, bench, version)
    rep = {}
    if (d / "report.json").exists():
        from .io import read_json
        rep = read_json(d / "report.json")
    if rep.get("rungs"):
        return rep["rungs"]
    names = [p.stem for p in d.glob("*.jsonl") if p.stem not in SPECIAL]
    sizes = {n: sum(1 for ln in open(d / f"{n}.jsonl", encoding="utf-8") if ln.strip()) for n in names}
    splits = rep.get("splits", {})
    out = []
    for i, n in enumerate(ordered(sizes)):
        short = (splits.get(n) or {}).get("shortfall") or 0
        out.append({"name": n, "alias": n if n in ALIASES else None, "rank": i + 1,
                    "requested": (splits.get(n) or {}).get("requested") or sizes[n], "n": sizes[n], "capped": short > 0})
    return out


def _find(rs: list[dict], split: str) -> dict | None:
    return next((r for r in rs if split in (r["name"], r.get("alias"))), None)


def resolve(ws: Workspace, bench: str, split: str, version: str | None = None) -> str:
    """Canonical split name for a name or alias (a capped rung -> the first capped rung).
    Unknown names pass through unchanged when the bench is not frozen (the caller reports it)."""
    if split in SPECIAL:
        return split
    rs = rungs(ws, bench, version)
    if not rs:
        return split
    r = _find(rs, split)
    if r is None:
        have = ", ".join(r["name"] + (f" ({r['alias']})" if r.get("alias") and r["alias"] != r["name"] else "") for r in rs)
        raise ConfigError(f"bench {bench} has no split {split!r} (have: {have}, holdout, full)")
    if r.get("capped"):
        return next(x["name"] for x in rs if x.get("capped"))
    return r["name"]


def info(ws: Workspace, bench: str, split: str, version: str | None = None) -> dict:
    """name, alias, rank, n, capped, version, label of a split (any accepted spelling)."""
    from . import manifests
    v = version or manifests.current_version(ws, bench)
    name = resolve(ws, bench, split, v)
    if name in SPECIAL:
        try:
            n = len(manifests.load(ws, bench, name, v))
        except ConfigError:
            n = None
        out = {"name": name, "alias": None, "rank": None, "n": n, "capped": False}
    else:
        r = _find(rungs(ws, bench, v), name) or {"name": name, "alias": None, "rank": None, "n": None, "capped": False}
        out = {k: r.get(k) for k in ("name", "alias", "rank", "n", "capped")}
    out["version"] = v
    out["label"] = label(out)
    return out


def label(i: dict) -> str:
    if i.get("capped"):
        return f"all ({i['n']})"
    if i.get("alias") and i["alias"] != i["name"]:
        return f"{i['name']} ({i['alias']})"
    return i["name"]


def _safe_info(ws, bench, split) -> dict | None:
    if not bench:
        return None
    try:
        return info(ws, bench, split)
    except (ConfigError, OSError, ValueError):
        return None


def is_smoke(ws: Workspace, bench: str | None, split: str) -> bool:
    i = _safe_info(ws, bench, split)
    return (i["rank"] == 1 and i["alias"] == "smoke") if i and i["rank"] else split == "smoke"


def is_results_grade(ws: Workspace, bench: str | None, split: str) -> bool:
    i = _safe_info(ws, bench, split)
    if i is None:
        return split in ("validation", *SPECIAL)
    return (i["name"] in SPECIAL or i["alias"] == "validation"
            or bool(i["alias"] is None and i["rank"] and i["rank"] > RESULTS_RANK))  # rungs above validation
