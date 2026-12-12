"""`vexp index` / `vexp query`: `<storage>/results.sqlite`, a derived index of the run records.

The run directories (run.json + predictions.jsonl) and adopted.toml stay the source of truth; the
index only makes many runs quick to filter, join and compare. It can be deleted at any time: the next
command that needs it builds it again. Nothing else in vexp writes results to it.

Update is incremental: a run is read again only when the size or write time of its two files changed
(or everything, when the schema, the vexp version or the [checks] thresholds changed); runs whose
directory is gone are dropped. One transaction per update, so readers never see half an update.
`vexp table`, `vexp index` and `vexp query` update it first, so they never show stale results.

"Superseded": of the runs with the same bench, protocol, model, split and manifest version, only the
last finished one is current (one that scored no sample never replaces one that did). Older ones stay
in the index with `superseded = 1`. A rate, accuracy or CI bound is a fraction, as in run.json.

Table layout and the `latest` / `leaderboard` views started from the unreleased `report_db.py` draft.
Standard-library `sqlite3` only.
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path

from . import __version__, adopt, checks, stats
from .config import ConfigError, Workspace
from .io import read_json, stable_hash

FILE = "results.sqlite"
SCHEMA_VERSION = "vexp_index_v1"

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE runs (
  run_id TEXT PRIMARY KEY, bench TEXT, protocol TEXT, model TEXT, split TEXT, split_alias TEXT,
  split_n INTEGER, split_capped INTEGER, manifest_version TEXT, manifest_sha256 TEXT,
  model_identity TEXT, settings_hash TEXT, scorer TEXT, vexp_version TEXT, workspace_commit TEXT,
  started TEXT, finished TEXT, n_total INTEGER, n_scored INTEGER, n_error INTEGER, n_unparsed INTEGER,
  n_truncated INTEGER, accuracy REAL, ci_low REAL, ci_high REAL, mean_score REAL, checks TEXT,
  superseded INTEGER NOT NULL DEFAULT 0, fingerprint TEXT, record TEXT);
CREATE TABLE metrics (run_id TEXT, metric TEXT, value REAL, n INTEGER,
  PRIMARY KEY (run_id, metric)) WITHOUT ROWID;
CREATE TABLE strata (run_id TEXT, stratum TEXT, n INTEGER, correct INTEGER, accuracy REAL,
  PRIMARY KEY (run_id, stratum)) WITHOUT ROWID;
CREATE TABLE predictions (run_id TEXT, sample_id TEXT, stratum TEXT, status TEXT, correct INTEGER,
  score REAL, parse_status TEXT, parsed TEXT, gold TEXT, finish_reason TEXT, error TEXT,
  reused_from TEXT, counts TEXT, PRIMARY KEY (run_id, sample_id)) WITHOUT ROWID;
CREATE TABLE adoptions (run_id TEXT, model TEXT, from_identity TEXT, to_identity TEXT, date TEXT);
CREATE INDEX runs_key ON runs (bench, model, protocol, split);
CREATE INDEX predictions_sample ON predictions (sample_id);
CREATE VIEW latest AS SELECT * FROM runs WHERE superseded = 0;
CREATE VIEW leaderboard AS
  SELECT bench, split, protocol, model, accuracy, ci_low, ci_high, mean_score, n_scored, n_total,
         n_error, n_unparsed, checks, manifest_version, finished, run_id FROM latest;
CREATE VIEW flips AS
  SELECT a.bench, a.split, a.model AS model_a, a.protocol AS protocol_a, b.model AS model_b,
         b.protocol AS protocol_b, COUNT(*) AS n, SUM(pb.correct > pa.correct) AS gained,
         SUM(pb.correct < pa.correct) AS lost, AVG(pb.correct) - AVG(pa.correct) AS delta,
         a.run_id AS run_a, b.run_id AS run_b
  FROM latest a JOIN latest b ON b.bench = a.bench AND b.split = a.split
       AND b.manifest_version = a.manifest_version AND b.run_id != a.run_id
  JOIN predictions pa ON pa.run_id = a.run_id AND pa.status = 'ok'
  JOIN predictions pb ON pb.run_id = b.run_id AND pb.sample_id = pa.sample_id AND pb.status = 'ok'
  GROUP BY a.run_id, b.run_id;
"""
TABLES = ("runs", "metrics", "strata", "predictions")

RUN_COLUMNS = ("run_id bench protocol model split split_alias split_n split_capped manifest_version manifest_sha256 "
               "model_identity settings_hash scorer vexp_version workspace_commit started finished n_total n_scored "
               "n_error n_unparsed n_truncated accuracy ci_low ci_high mean_score checks fingerprint record").split()

MARK_SUPERSEDED = """
UPDATE runs SET superseded = run_id NOT IN (SELECT run_id FROM (
  SELECT run_id, ROW_NUMBER() OVER (PARTITION BY bench, protocol, model, split, manifest_version
    ORDER BY n_scored > 0 DESC, finished DESC, fingerprint DESC, run_id DESC) AS k FROM runs) WHERE k = 1)"""


def path(ws: Workspace) -> Path:
    return ws.storage / FILE


def _numeric(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _text(v) -> str | None:
    return v if v is None or isinstance(v, str) else json.dumps(v, ensure_ascii=False)


# ------------------------------------------------------------------ reading records

def _fingerprint(d: Path) -> str:
    """Write time and size of the two record files, run.json's write time first (it breaks ties)."""
    out = []
    for f in ("run.json", "predictions.jsonl"):
        p = d / f
        s = p.stat() if p.exists() else None
        out.append(f"{s.st_mtime_ns:020d}:{s.st_size}" if s else "-")
    return " ".join(out)


def _signature(ws: Workspace) -> str:
    """What the derived columns depend on besides the records: a change rebuilds every row."""
    return stable_hash({"schema": SCHEMA_VERSION, "vexp": __version__, "checks": ws.data.get("checks", {})})


def _insert_run(con: sqlite3.Connection, ws: Workspace, d: Path, fp: str) -> None:
    from .runner import _latest
    r = read_json(d / "run.json")
    if r["run_id"] != d.name:
        raise ValueError(f"run.json names another run ({r['run_id']})")
    m, preds = r["metrics"], list(_latest(d / "predictions.jsonl").values())
    ok = [p for p in preds if p.get("status") == "ok"]
    truncated = sum(p.get("finish_reason") == "length" for p in ok)
    try:
        verdict = checks.worst(checks.check_run(ws, d))
    except Exception as e:  # a check that cannot run here (bench not on this site) is shown, not fatal
        verdict = f"error: {type(e).__name__}"
    lo, hi = m.get("ci95") or (None, None)
    row = {**{k: r.get(k) for k in ("run_id", "bench", "protocol", "model", "split", "split_alias", "manifest_sha256",
                                    "model_identity", "scorer", "vexp_version", "started", "finished")},
           "split_n": r.get("split_n") or m["n_total"], "split_capped": int(bool(r.get("split_capped"))),
           "manifest_version": r.get("manifest_version", "v1"), "settings_hash": r.get("bench_run_hash"),
           "workspace_commit": (r.get("workspace_git") or {}).get("commit"),
           **{k: m.get(k) for k in ("n_total", "n_scored", "n_error", "n_unparsed", "accuracy", "mean_score")},
           "n_truncated": truncated, "ci_low": lo, "ci_high": hi, "checks": verdict, "fingerprint": fp,
           "record": json.dumps(r, ensure_ascii=False)}
    con.execute(f"INSERT INTO runs ({', '.join(RUN_COLUMNS)}) VALUES ({', '.join('?' * len(RUN_COLUMNS))})",
                [row[c] for c in RUN_COLUMNS])
    # means of every per-sample count a scorer or protocol records (`n_tool_calls` -> `mean_tool_calls`)
    counts: dict[str, list[float]] = {}
    for p in ok:
        for k, v in p.items():
            if k.startswith("n_") and _numeric(v):
                counts.setdefault(f"mean_{k[2:]}", []).append(float(v))
    con.executemany("INSERT INTO metrics VALUES (?, ?, ?, ?)",
                    [(r["run_id"], k, sum(v) / len(v), len(v)) for k, v in counts.items()])
    con.executemany("INSERT INTO strata VALUES (?, ?, ?, ?, ?)",
                    [(r["run_id"], s, v["n"], v["correct"], v["accuracy"]) for s, v in m.get("by_stratum", {}).items()])
    con.executemany("INSERT INTO predictions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [(
        r["run_id"], p["sample_id"], _text(p.get("stratum")), p.get("status"),
        None if p.get("correct") is None else int(bool(p["correct"])), p.get("score"), p.get("parse_status"),
        _text(p.get("parsed")), _text(p.get("gold")), p.get("finish_reason"), p.get("error"), p.get("reused_from"),
        json.dumps(c, sort_keys=True) if (c := {k: v for k, v in p.items() if k.startswith("n_") and _numeric(v)}) else None)
        for p in preds])


# ------------------------------------------------------------------ update

def _meta(con: sqlite3.Connection) -> dict:
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'meta'").fetchone():
        return {}
    return dict(con.execute("SELECT key, value FROM meta"))


def _reset(con: sqlite3.Connection) -> None:
    """Drop every object and create the schema, inside the caller's transaction."""
    for kind, name in con.execute("SELECT type, name FROM sqlite_master WHERE type IN ('view', 'table') "
                                  "AND name NOT LIKE 'sqlite_%' ORDER BY type DESC").fetchall():
        con.execute(f'DROP {kind.upper()} "{name}"')
    for stmt in SCHEMA.split(";\n"):
        if stmt.strip():
            con.execute(stmt)


def _update(con: sqlite3.Connection, ws: Workspace, rebuild: bool) -> dict:
    con.execute("BEGIN IMMEDIATE")  # one writer at a time; others wait, then find nothing left to do
    try:
        sig, ad = _signature(ws), adopt.path(ws)
        ad_fp = f"{ad.stat().st_mtime_ns}:{ad.stat().st_size}" if ad.exists() else "-"
        if rebuild or _meta(con).get("signature") != sig:
            _reset(con)
        meta = _meta(con)
        old = dict(con.execute("SELECT run_id, fingerprint FROM runs"))
        now = {}
        if ws.runs_dir.is_dir():
            now = {d.name: _fingerprint(d) for d in sorted(ws.runs_dir.iterdir()) if (d / "run.json").exists()}
        gone, changed = [r for r in old if r not in now], [r for r in now if old.get(r) != now[r]]
        for rid in gone + [r for r in changed if r in old]:
            for t in TABLES:
                con.execute(f"DELETE FROM {t} WHERE run_id = ?", (rid,))
        skipped = []
        for rid in changed:
            con.execute("SAVEPOINT run")
            try:
                _insert_run(con, ws, ws.runs_dir / rid, now[rid])
            except (ValueError, KeyError, TypeError, AttributeError) as e:  # being written, or damaged: named, retried next time
                con.execute("ROLLBACK TO run")
                skipped.append((rid, f"{type(e).__name__}: {e}"))
            con.execute("RELEASE run")
        if gone or changed:
            con.execute(MARK_SUPERSEDED)
        if meta.get("adoptions") != ad_fp:
            con.execute("DELETE FROM adoptions")
            con.executemany("INSERT INTO adoptions VALUES (?, ?, ?, ?, ?)", [
                (r, e.get("model"), e.get("from"), e.get("to"), e.get("date")) for e in adopt.entries(ws) for r in e.get("runs", [])])
        con.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [
            ("schema_version", SCHEMA_VERSION), ("signature", sig), ("adoptions", ad_fp), ("workspace", ws.name),
            ("vexp_version", __version__), ("units", "rates, accuracies and CI bounds are fractions (0-1)")])
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return {"read": len(changed) - len(skipped), "unchanged": len(now) - len(changed), "dropped": len(gone), "skipped": skipped}


def _connect(p: Path | str) -> sqlite3.Connection:
    return sqlite3.connect(p, timeout=120, isolation_level=None)


@contextlib.contextmanager
def opened(ws: Workspace, rebuild: bool = False):
    """(connection, update summary), the index brought up to date first. Without a runs directory the
    (empty) index lives in memory: nothing is written. A damaged file is replaced: it is derived."""
    p = path(ws) if ws.runs_dir.is_dir() else ":memory:"
    con = _connect(p)
    try:
        try:
            res = _update(con, ws, rebuild)
        except sqlite3.OperationalError as e:
            raise ConfigError(f"results index {p}: {e}") from None
        except sqlite3.DatabaseError:  # not a database, or damaged
            con.close()
            Path(p).unlink()
            con = _connect(p)
            res = _update(con, ws, False)
        yield con, res
    finally:
        con.close()


# ------------------------------------------------------------------ queries

def records(con: sqlite3.Connection) -> list[dict]:
    """run.json of every indexed run, plus `_superseded`, `_checks` and `_means` ({metric: value})."""
    means: dict[str, dict] = {}
    for rid, k, v in con.execute("SELECT run_id, metric, value FROM metrics"):
        means.setdefault(rid, {})[k] = v
    return [{**json.loads(rec), "_superseded": bool(s), "_checks": c, "_means": means.get(rid, {})}
            for rid, rec, s, c in con.execute("SELECT run_id, record, superseded, checks FROM runs ORDER BY run_id")]


def query(con: sqlite3.Connection, sql: str) -> tuple[list[str], list[tuple]]:
    """One read-only statement. `mcnemar(gained, lost)` is available: the exact p of `vexp compare`."""
    con.create_function("mcnemar", 2, lambda g, l: None if g is None or l is None else stats.mcnemar(int(g), int(l)),
                        deterministic=True)
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
    con.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY)
    try:
        cur = con.execute(sql)
        return [c[0] for c in cur.description or []], cur.fetchall()
    except sqlite3.Error as e:
        raise ConfigError(f"query: {e} (one read-only SELECT; `vexp index --schema` lists tables and columns)") from None
    finally:
        con.set_authorizer(None)
