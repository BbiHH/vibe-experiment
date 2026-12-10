"""Size-named rungs with aliases, rank-based gating, capped rungs, versioned extend-freeze, run metadata."""
import json
import shutil
from collections import Counter

import pytest

from vexp import cli, config, jobqueue, ladder, manifests
from vexp.io import read_json, read_jsonl, sha256_file

LEGACY = "budgets = { smoke = 4, quick = 32, standard = 64, validation = 128 }"


def _budgets(ws_dir, line):
    cfg = ws_dir / "vexp.toml"
    text = cfg.read_text()
    assert LEGACY in text or "budgets = [" in text
    import re
    cfg.write_text(re.sub(r"^budgets = .*$", line, text, count=1, flags=re.M))


def _ws():
    return config.load()


def _ids(rows):
    return [r["sample_id"] for r in rows]


def _run(capsys, *argv):
    capsys.readouterr()
    rc = cli.main(list(argv))
    return rc, capsys.readouterr()


def test_size_named_rungs_and_aliases_are_one_run(ws_dir, capsys):
    _budgets(ws_dir, "budgets = [4, 32, 64, 128]")
    cli.main(["freeze", "toy"])
    rc, out = _run(capsys, "run", "-b", "toy", "-m", "mock-a", "-s", "quick")
    assert rc == 2 and "not confirmed" in out.err                 # new budgets change results: a new yes
    cli.main(["confirm", "-b", "toy", "--said", "ok (test)"])
    ws = _ws()
    assert manifests.splits_of(ws, "toy") == ["n4", "n32", "n64", "n128", "holdout", "full"]
    assert [(r["name"], r["alias"]) for r in ladder.rungs(ws, "toy")] == [
        ("n4", "smoke"), ("n32", "quick"), ("n64", "standard"), ("n128", "validation")]
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "quick"]) == 0
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "n32"]) == 0
    runs = [d for d in ws.runs_dir.iterdir() if (d / "run.json").exists()]
    assert len(runs) == 1 and "-n32-" in runs[0].name
    meta = read_json(runs[0] / "run.json")
    assert (meta["split"], meta["split_alias"], meta["split_n"], meta["manifest_version"], meta["split_label"]) == \
        ("n32", "quick", 32, "v1", "n32 (quick)")
    _, out = _run(capsys, "table")
    assert "| n32 (quick) |" in out.out
    _, out = _run(capsys, "runs", "--split", "quick")
    assert runs[0].name in out.out
    _, out = _run(capsys, "show", "mock-a-quick")               # alias in a run ref
    assert '"split_alias": "quick"' in out.out
    _, out = _run(capsys, "budgets")
    assert "| n32 (quick) | 32 |" in out.out
    rc, out = _run(capsys, "run", "-b", "toy", "-m", "mock-a", "-s", "nope")
    assert rc == 2 and "has no split 'nope' (have: n4 (smoke), n32 (quick)" in out.err


def test_gating_goes_by_rank_not_name(ws_dir, capsys):
    _budgets(ws_dir, "budgets = [4, 32, 64, 128]")
    cli.main(["freeze", "toy"])
    p = ws_dir / "benches/toy.toml"
    p.write_text(p.read_text().replace("Answer with the option", "Reply with the option", 1))
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "n4"]) == 0          # rank 1 = smoke: no yes needed
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "n32"]) == 2
    assert "not confirmed" in capsys.readouterr().err
    cli.main(["confirm", "-b", "toy", "--said", "ok (test)"])
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text() + '\n[phases]\norder = ["setup", "main"]\nresults_from = "main"\n')
    capsys.readouterr()
    for split in ("validation", "n128", "holdout"):
        assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", split]) == 2, split
        assert "wait for phase 'main'" in capsys.readouterr().err
        assert cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", split]) == 2
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "standard"]) == 0     # n64: routine
    assert cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "standard"]) == 0
    assert jobqueue.Store(_ws()).read()["jobs"]["j1"]["split"] == "n64"


def test_capped_rungs_are_the_whole_rest_and_one_run(ws_dir, capsys):
    _budgets(ws_dir, "budgets = [4, 32, 300, 512]")          # pool 400, holdout 128 -> rungs capped at 272
    cli.main(["freeze", "toy"])
    ws = _ws()
    rs = {r["name"]: r for r in ladder.rungs(ws, "toy")}
    assert rs["n300"]["capped"] and rs["n512"]["capped"] and rs["n300"]["n"] == rs["n512"]["n"] == 272
    assert len(manifests.load(ws, "toy", "holdout")) == 128          # the holdout survives a small pool
    assert ladder.resolve(ws, "toy", "validation") == ladder.resolve(ws, "toy", "n512") == "n300"
    assert ladder.info(ws, "toy", "standard")["label"] == "all (272)"
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text().replace('mode = "record"', 'mode = "off"'))
    cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "standard,validation"])
    assert len(list(ws.runs_dir.iterdir())) == 1                     # two capped rungs: one sample set, one run
    _, out = _run(capsys, "table")
    assert "| all (272) |" in out.out
    _, out = _run(capsys, "runs", "--split", "all")
    assert "-n300-" in out.out
    _, out = _run(capsys, "log", "n300")
    assert "(all (272), manifest v1)" in out.out


def test_legacy_named_budgets_keep_working(ws_dir, capsys):
    cli.main(["freeze", "toy"])
    ws = _ws()
    assert manifests.splits_of(ws, "toy") == ["smoke", "quick", "standard", "validation", "holdout", "full"]
    assert "rungs" not in manifests.report(ws, "toy")
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "quick"]) == 0
    meta = read_json(next(ws.runs_dir.iterdir()) / "run.json")
    assert meta["split"] == "quick" and meta["split_label"] == "quick" and meta["run_id"].startswith("toy-direct-mock-a-quick-")
    assert ladder.is_results_grade(ws, "toy", "validation") and not ladder.is_results_grade(ws, "toy", "standard")
    assert ladder.is_smoke(ws, "toy", "smoke") and not ladder.is_smoke(ws, "toy", "quick")


def _stratum_shares(rows):
    c = Counter(str(r["stratum"]) for r in rows)
    return {k: v / len(rows) for k, v in c.items()}


def test_extend_keeps_old_samples_as_prefix_and_holdout(ws_dir, capsys):
    cli.main(["freeze", "toy"])                                        # v1: legacy names, 4/32/64/128
    ws = _ws()
    v1 = {s: _ids(manifests.load(ws, "toy", s)) for s in manifests.splits_of(ws, "toy")}
    v1_hashes = {p.name: sha256_file(p) for p in (ws_dir / "manifests/toy").glob("*.*")}
    cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "quick"])     # an old run
    _budgets(ws_dir, "budgets = [4, 64, 256, 512]")
    rc, out = _run(capsys, "freeze", "toy", "--extend")
    assert rc == 0 and "v1 -> v2 (128 samples kept as the prefix, 144 drawn" in out.out
    ws = _ws()
    assert manifests.current_version(ws, "toy") == "v2"
    assert {p.name: sha256_file(p) for p in (ws_dir / "manifests/toy").glob("*.*")
            if p.name != "CURRENT"} == v1_hashes                        # v1 untouched
    v2 = {s: _ids(manifests.load(ws, "toy", s)) for s in manifests.splits_of(ws, "toy")}
    assert v2["n4"] == v1["smoke"]
    assert v2["n64"] == v1["standard"]                                 # new quick = old standard
    assert v2["n256"][:128] == v1["validation"]                        # new standard = old validation + draws
    assert v2["n512"][:256] == v2["n256"]
    assert v2["holdout"] == v1["holdout"] and v2["full"] == v1["full"]
    assert not set(v2["n512"]) & set(v2["holdout"])
    assert len(v2["n512"]) == 272 and ladder.info(ws, "toy", "validation")["label"] == "all (272)"
    pool = _stratum_shares(manifests.load(ws, "toy", "full"))
    n256 = _stratum_shares(manifests.load(ws, "toy", "n256"))
    assert all(abs(n256.get(k, 0) - v) < 0.05 for k, v in pool.items()), (n256, pool)
    rep = manifests.report(ws, "toy")
    assert rep["algorithm"] == "extend_v1" and rep["parent"]["version"] == "v1" and rep["stratum_key"] == "category"
    assert manifests.verify(ws, "toy") == []
    capsys.readouterr()
    assert cli.main(["check", "mock-a-quick"]) == 0                    # the old run still checks against v1
    import re
    assert re.search(r"PASS\s+manifest_unchanged", capsys.readouterr().out)
    cli.main(["confirm", "-b", "toy", "--said", "ok (test)"])
    cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "quick"])     # quick now means v2's n64
    metas = [read_json(d / "run.json") for d in ws.runs_dir.iterdir()]
    new = next(m for m in metas if m["split"] == "n64")
    assert new["manifest_version"] == "v2" and new["split_alias"] == "quick"
    assert new["metrics"]["n_total"] == 64


def test_extend_refuses_to_drop_and_freeze_refuses_to_rewrite(ws_dir, capsys):
    cli.main(["freeze", "toy"])
    _budgets(ws_dir, "budgets = [4, 64, 256, 512]")
    cli.main(["freeze", "toy", "--extend"])
    _budgets(ws_dir, "budgets = [4, 32]")
    rc, out = _run(capsys, "freeze", "toy", "--extend")
    assert rc == 2 and "never drops samples" in out.err
    rc, out = _run(capsys, "freeze", "toy", "--force")
    assert rc == 2 and "versions are never rewritten" in out.err
    _budgets(ws_dir, "budgets = [4, 64, 256, 512, 1024]")
    assert cli.main(["freeze", "toy", "--extend"]) == 0                # v3 on top of v2
    ws = _ws()
    assert manifests.versions(ws, "toy") == ["v1", "v2", "v3"] and manifests.current_version(ws, "toy") == "v3"
    assert _ids(manifests.load(ws, "toy", "n256", "v3")) == _ids(manifests.load(ws, "toy", "n256", "v2"))


def test_extend_an_adopted_bench_reads_keys_from_manifest_meta(ws_dir, capsys):
    cli.main(["freeze", "toy"])
    old = ws_dir / "old_manifests/toy"
    old.mkdir(parents=True)
    for s in ("smoke", "quick", "standard", "validation", "holdout", "full"):  # rows of another tool: ids only
        rows = read_jsonl(ws_dir / f"manifests/toy/{s}.jsonl")
        (old / f"{s}.jsonl").write_text("".join(json.dumps({"sample_id": r["sample_id"]}) + "\n" for r in rows))
    shutil.rmtree(ws_dir / "manifests/toy")
    (old / "manifest_meta.json").write_text(json.dumps({"algorithm": "ladder_v2", "stratum_key": "category",
                                                        "balance_key": "answer", "seed": 0}))
    p = ws_dir / "benches/toy.toml"
    text = p.read_text().replace('stratum_key = "category"\n', "").replace('balance_key = "answer"\n', "")
    p.write_text('manifests = "old_manifests/toy"\n' + text)
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text().replace('mode = "record"', 'mode = "off"'))
    assert cli.main(["freeze", "toy", "--adopt"]) == 0
    before = {f.name: sha256_file(f) for f in old.iterdir()}
    _budgets(ws_dir, "budgets = [4, 64, 256, 512]")
    assert cli.main(["freeze", "toy", "--extend"]) == 0
    ws = _ws()
    assert {f.name: sha256_file(f) for f in old.iterdir()} == before   # the adopted dir is never modified
    rep = manifests.report(ws, "toy")
    assert rep["stratum_key"] == "category" and rep["balance_key"] == "answer" and rep["base_algorithm"] == "ladder_v2"
    assert manifests.version_dir(ws, "toy") == ws_dir / "manifests/toy/v2"
    assert _ids(manifests.load(ws, "toy", "n64"))[:64] == _ids(read_jsonl(old / "standard.jsonl"))
    assert manifests.verify(ws, "toy") == []
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "quick"]) == 0
