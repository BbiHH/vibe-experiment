"""vexp index / query: the sqlite index equals the run records, updates incrementally, can always be
rebuilt from them, and cannot be written through a query."""
import json
import shutil

import pytest

from vexp import adopt, analysis, cli, config, index


@pytest.fixture
def iws(ws_dir):
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text().replace('mode = "record"', 'mode = "off"'))
    assert cli.main(["freeze", "toy"]) == 0
    assert cli.main(["run", "-b", "toy", "-m", "mock-a,mock-b", "-p", "direct,cot", "-s", "quick,standard"]) == 0
    return ws_dir


def _update(**kw):
    with index.opened(config.load(), **kw) as (_, res):
        return {k: v for k, v in res.items()}


def _q(sql):
    with index.opened(config.load()) as (con, _):
        return index.query(con, sql)[1]


def _supersede(ws_dir):
    p = ws_dir / "models/mock-a.toml"
    p.write_text(p.read_text().replace("accuracy = 0.60", "accuracy = 0.70"))
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-p", "direct", "-s", "quick"]) == 0


def test_index_equals_the_run_records(iws):
    ws = config.load()
    runs = {r["run_id"]: r for r in analysis.all_runs(ws)}
    got = {r[0]: r[1:] for r in _q("SELECT run_id, accuracy, ci_low, ci_high, n_scored, n_total, checks FROM leaderboard")}
    assert set(got) == set(runs) and len(runs) == 8
    for rid, r in runs.items():
        m = r["metrics"]
        assert got[rid][:5] == (m["accuracy"], *m["ci95"], m["n_scored"], m["n_total"])
        assert got[rid][5] in ("PASS", "WARN", "FAIL")
        preds = {(p["sample_id"], int(p["correct"])) for p in analysis.preds(ws.runs_dir / rid)}
        assert set(_q(f"SELECT sample_id, correct FROM predictions WHERE run_id = '{rid}'")) == preds
        assert dict(_q(f"SELECT stratum, n FROM strata WHERE run_id = '{rid}'")) == {s: v["n"] for s, v in m["by_stratum"].items()}


def test_flips_and_mcnemar_equal_compare(iws):
    ws = config.load()
    rows = _q("SELECT run_a, run_b, n, gained, lost, delta, mcnemar(gained, lost) FROM flips")
    assert len(rows) == 2 * 4 * 3                               # ordered pairs among 4 systems, per split
    for a, b, n, g, l, d, p in rows:
        c = analysis.compare(ws.runs_dir / a, ws.runs_dir / b)
        assert (n, g, l, p) == (c["n_common"], len(c["gained"]), len(c["lost"]), c["p_mcnemar"])
        assert d == pytest.approx(c["acc_b"] - c["acc_a"])


def test_update_is_incremental_and_drops_removed_runs(iws):
    assert _update()["read"] == 8
    assert _update() == {"read": 0, "unchanged": 8, "dropped": 0, "skipped": []}
    ws = config.load()
    d = sorted(ws.runs_dir.iterdir())[0]
    rows = analysis.preds(d)
    rows[0]["correct"] = 1 - int(rows[0]["correct"])
    (d / "predictions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows) + " \n")
    assert _update()["read"] == 1
    assert _q(f"SELECT correct FROM predictions WHERE run_id = '{d.name}' AND sample_id = '{rows[0]['sample_id']}'") == [(rows[0]["correct"],)]
    shutil.rmtree(d)
    assert _update() == {"read": 0, "unchanged": 7, "dropped": 1, "skipped": []}
    assert _q(f"SELECT COUNT(*) FROM predictions WHERE run_id = '{d.name}'") == [(0,)]


def test_changed_checks_and_rebuild_read_everything_and_a_damaged_file_is_replaced(iws):
    _update()
    before = _q("SELECT * FROM predictions ORDER BY run_id, sample_id")
    assert _update(rebuild=True)["read"] == 8
    cfg = iws / "vexp.toml"
    cfg.write_text(cfg.read_text().replace("max_unparsed_rate = 0.05", "max_unparsed_rate = 0.04"))
    assert _update()["read"] == 8
    index.path(config.load()).write_bytes(b"not a database" * 500)
    assert _update()["read"] == 8
    assert _q("SELECT * FROM predictions ORDER BY run_id, sample_id") == before


def test_unreadable_run_is_named_and_the_rest_is_indexed(iws, capsys):
    d = sorted(config.load().runs_dir.iterdir())[0]
    good = (d / "run.json").read_text()
    (d / "run.json").write_text(good[:100])                     # caught while being written
    assert cli.main(["index"]) == 1
    cap = capsys.readouterr()
    assert d.name in cap.err and "7 runs" in cap.out and "not indexed 1" in cap.out
    (d / "run.json").write_text(good)
    assert cli.main(["index"]) == 0


def test_superseded_runs_leave_the_table_but_stay_in_the_index(iws, capsys):
    _supersede(iws)
    assert _q("SELECT COUNT(*), SUM(superseded) FROM runs") == [(9, 1)]
    capsys.readouterr()
    sel = ["table", "--bench", "toy", "--model", "mock-a", "--split", "quick", "--protocol", "direct"]
    assert cli.main(sel) == 0
    out = capsys.readouterr().out
    assert out.count("| mock-a |") == 1 and "1 older run(s)" in out
    new = _q("SELECT accuracy FROM latest WHERE model = 'mock-a' AND protocol = 'direct' AND split = 'quick'")[0][0]
    assert f"{100 * new:.1f} ±" in out
    assert cli.main([*sel, "--all"]) == 0
    assert capsys.readouterr().out.count("| mock-a |") == 2


def test_a_run_that_scored_nothing_does_not_supersede(iws):
    _supersede(iws)
    ws = config.load()
    rid = _q("SELECT run_id FROM latest WHERE model = 'mock-a' AND protocol = 'direct' AND split = 'quick'")[0][0]
    p = ws.runs_dir / rid / "run.json"
    r = json.loads(p.read_text())
    r["metrics"].update(n_scored=0, accuracy=None)
    p.write_text(json.dumps(r))
    assert _q(f"SELECT superseded FROM runs WHERE run_id = '{rid}'") == [(1,)]


def test_table_shows_means_of_per_sample_counts(iws, capsys):
    ws = config.load()
    d = next(x for x in ws.runs_dir.iterdir() if x.name.startswith("toy-direct-mock-a-quick"))
    rows = analysis.preds(d)
    for i, r in enumerate(rows):
        r.update(n_lenient_correct=int(i % 4 != 0), n_tool_calls=i % 2)
    (d / "predictions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    cfg = iws / "vexp.toml"
    cfg.write_text(cfg.read_text() + '\n[table]\nmetrics = ["mean_lenient_correct"]\n')
    assert cli.main(["table", "--split", "quick"]) == 0
    out = capsys.readouterr().out
    assert "lenient_correct %" in out and "| 75.0 |" in out
    assert cli.main(["table", "--split", "quick", "--metrics", "mean_tool_calls", "--by-stratum"]) == 0
    out = capsys.readouterr().out
    assert "| tool_calls |" in out and "| 0.50 |" in out and "lenient" not in out
    assert len({line.count("|") for line in out.strip().splitlines() if line}) == 1


def test_query_formats_and_refusals(iws, capsys):
    sql = "SELECT model, COUNT(*) AS n FROM runs GROUP BY model ORDER BY model"
    assert cli.main(["query", sql]) == 0
    assert "| mock-a | 4 |" in capsys.readouterr().out
    assert cli.main(["query", sql, "--format", "csv"]) == 0
    assert capsys.readouterr().out == "model,n\nmock-a,4\nmock-b,4\n"
    assert cli.main(["query", sql, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)[1] == {"model": "mock-b", "n": 4}
    assert cli.main(["query", "SELECT run_id FROM runs", "-n", "3"]) == 0
    assert "3 of 8 rows" in capsys.readouterr().out
    for bad in ("DELETE FROM runs", "DROP TABLE runs", f"ATTACH DATABASE '{iws}/x.db' AS x", "PRAGMA journal_mode = WAL",
                "SELECT nope FROM runs", "SELECT 1; SELECT 2"):
        assert cli.main(["query", bad]) == 2, bad
    assert _q("SELECT COUNT(*) FROM runs") == [(8,)] and not (iws / "x.db").exists()


def test_adoptions_are_indexed(iws):
    ws = config.load()
    rid = sorted(p.name for p in ws.runs_dir.iterdir())[0]
    _update()
    adopt.record(ws, {"model": "mock-a", "from": "old", "to": "new", "ok": [(rid, "log")], "refused": []}, "yes", "record")
    assert _q("SELECT run_id, from_identity, to_identity FROM adoptions") == [(rid, "old", "new")]


def test_no_runs_writes_nothing(ws_dir, capsys):
    assert cli.main(["table"]) == 0
    assert "(no runs)" in capsys.readouterr().out
    assert not index.path(config.load()).exists()


def test_parallel_updates_agree(iws):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda _: _update(), range(8)))
    assert sum(r["read"] for r in res) == 8
