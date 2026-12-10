import json

import pytest

from vexp import analysis, checks, cli, config, manifests, runner


def test_end_to_end(ws_dir, capsys):
    assert cli.main(["freeze", "toy"]) == 0
    assert (ws_dir / "manifests/toy/SHA256SUMS").exists()
    assert cli.main(["freeze", "toy"]) == 2                      # frozen: needs --force
    assert cli.main(["run", "-b", "toy", "-m", "mock-a,mock-b", "-s", "quick,standard"]) == 0
    ws = config.load()
    runs = analysis.all_runs(ws)
    assert len(runs) == 4
    assert all(r["metrics"]["n_scored"] == r["metrics"]["n_total"] for r in runs)
    std = {r["model"]: r for r in runs if r["split"] == "standard"}
    assert std["mock-b"]["metrics"]["accuracy"] > std["mock-a"]["metrics"]["accuracy"]
    capsys.readouterr()
    assert cli.main(["compare", "mock-a-standard", "mock-b-standard"]) == 0
    out = capsys.readouterr().out
    assert "McNemar" in out and "common samples: 64" in out
    assert cli.main(["doctor"]) == 0
    assert cli.main(["check", "mock-a-quick"]) == 0
    assert cli.main(["table", "--by-stratum"]) == 0
    assert cli.main(["cases", "mock-a-quick", "wrong", "-n", "2"]) == 0
    assert cli.main(["log", "mock-a-quick", "--append"]) == 0
    assert "mock-a-quick" in (ws_dir / "RUNLOG.md").read_text()


def test_resume_and_errors(ws_dir, monkeypatch):
    cli.main(["freeze", "toy"])
    ws = config.load()
    from vexp import models
    real = models.MODEL_KINDS["mock"]
    calls = {"n": 0}

    def flaky(spec):
        inner = real(spec)
        def call(prompt, extra):
            calls["n"] += 1
            if extra["_sample"]["sample_id"].endswith(("1", "7")):
                raise TimeoutError("server down")
            return inner(prompt, extra)
        return call
    monkeypatch.setitem(models.MODEL_KINDS, "mock", flaky)
    out = runner.run(ws, "toy", "mock-a", "quick", log=lambda *_: None)
    meta = json.loads((out / "run.json").read_text())
    assert meta["metrics"]["n_error"] > 0
    assert meta["metrics"]["n_scored"] + meta["metrics"]["n_error"] == 32
    assert checks.worst(checks.check_run(ws, out)) == "FAIL"
    n_err = meta["metrics"]["n_error"]
    monkeypatch.setitem(models.MODEL_KINDS, "mock", real)
    calls["n"] = 0
    out2 = runner.run(ws, "toy", "mock-a", "quick", log=lambda *_: None)
    assert out2 == out                                           # same run id: resumed
    meta = json.loads((out / "run.json").read_text())
    assert meta["metrics"]["n_scored"] == 32 and meta["metrics"]["n_error"] == 0
    assert len((out / "predictions.jsonl").read_text().splitlines()) == 32
    assert checks.worst(checks.check_run(ws, out)) == "PASS"


def test_run_id_tracks_outputs_not_transport(ws_dir):
    cli.main(["freeze", "toy"])
    ws = config.load()
    rid1 = runner.run_id_for(ws, "toy", "mock-a", "quick")[0]
    p = ws_dir / "models/mock-a.toml"
    p.write_text(p.read_text() + "timeout_s = 5\n")
    assert runner.run_id_for(ws, "toy", "mock-a", "quick")[0] == rid1
    p.write_text(p.read_text().replace("0.60", "0.65"))
    assert runner.run_id_for(ws, "toy", "mock-a", "quick")[0] != rid1
    assert runner.run_id_for(ws, "toy", "mock-a", "quick", "cot")[0] != rid1


def test_manifest_tamper_detected(ws_dir):
    cli.main(["freeze", "toy"])
    ws = config.load()
    f = ws_dir / "manifests/toy/quick.jsonl"
    f.write_text("\n".join(f.read_text().splitlines()[1:]) + "\n")
    assert any("checksum" in p for p in manifests.verify(ws, "toy"))
    assert cli.main(["doctor"]) == 1


def test_credentials_refused(ws_dir):
    (ws_dir / "models/bad.toml").write_text('kind = "openai"\nmodel = "x"\napi_key = "abc"\n')
    assert cli.main(["doctor"]) == 1
    (ws_dir / "models/bad.toml").unlink()
    (ws_dir / "notes.md").write_text("key: sk-" + "a" * 30)
    assert cli.main(["doctor"]) == 1


def test_plugin_protocol_and_scorer(ws_dir):
    (ws_dir / "plugins/extra.py").write_text(
        "from vexp import register_protocol\n"
        "@register_protocol('shout')\n"
        "def shout(sample, prompt, spec):\n"
        "    return prompt.upper(), {'system': 'be brief'}\n")
    spec = (ws_dir / "benches/toy.toml").read_text()
    spec += '\n[protocols.loud]\nprompt = "{question}"\ntransform = "shout"\n'
    (ws_dir / "benches/toy.toml").write_text(spec)
    cli.main(["freeze", "toy"])
    assert cli.main(["run", "-b", "toy", "-m", "mock-b", "-s", "smoke", "-p", "loud"]) == 0
    ws = config.load()
    assert any(r["protocol"] == "loud" for r in analysis.all_runs(ws))


def test_new_bench_stub_parses(ws_dir):
    assert cli.main(["new-bench", "mine"]) == 0
    from vexp import benches
    ws = config.load()
    spec = benches.load_spec(ws, "mine")
    assert spec["scorer"] == "mcq_letter" and "direct" in spec["protocols"]
    assert cli.main(["new-model", "org/Some-Model"]) == 0
    assert (ws_dir / "models/some-model.toml").exists()


def test_init_relative_dir(tmp_path, monkeypatch):
    for k in ("VEXP_WORKSPACE", "VEXP_SITE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["init", "rel-ws", "--example"]) == 0
    monkeypatch.chdir(tmp_path / "rel-ws")
    assert (tmp_path / "rel-ws/storage/datasets/toy/data.jsonl").exists()
    assert cli.main(["freeze", "toy"]) == 0


def test_climbing_the_ladder_reuses_scored_samples(ws_dir, monkeypatch):
    cli.main(["freeze", "toy"])
    ws = config.load()
    from vexp import models
    real = models.MODEL_KINDS["mock"]
    calls = {"n": 0}

    def counting(spec):
        inner = real(spec)
        def call(prompt, extra):
            calls["n"] += 1
            return inner(prompt, extra)
        return call
    monkeypatch.setitem(models.MODEL_KINDS, "mock", counting)
    q = runner.run(ws, "toy", "mock-a", "quick", log=lambda *_: None)
    assert calls["n"] == 32
    s = runner.run(ws, "toy", "mock-a", "standard", log=lambda *_: None)
    assert calls["n"] == 64                                      # only the 32 new samples ran
    preds = [json.loads(x) for x in (s / "predictions.jsonl").read_text().splitlines()]
    assert sum("reused_from" in p for p in preds) == 32
    qa = {json.loads(x)["sample_id"]: json.loads(x)["correct"] for x in (q / "predictions.jsonl").read_text().splitlines()}
    assert all(qa[p["sample_id"]] == p["correct"] for p in preds if "reused_from" in p)
    runner.run(ws, "toy", "mock-b", "standard", log=lambda *_: None)
    assert calls["n"] == 128                                     # another model never reuses


def test_changing_the_scorer_rescores_without_model_calls(ws_dir, monkeypatch):
    from vexp import models
    from vexp.registry import SCORERS
    cli.main(["freeze", "toy"])
    ws = config.load()
    real = models.MODEL_KINDS["mock"]
    calls = {"n": 0}

    def counting(spec):
        inner = real(spec)
        def call(prompt, extra):
            calls["n"] += 1
            return inner(prompt, extra)
        return call
    monkeypatch.setitem(models.MODEL_KINDS, "mock", counting)
    monkeypatch.setitem(SCORERS, "says_a", lambda resp, sample, spec: {
        "parsed": resp, "parse_status": "ok", "correct": int(resp.strip().startswith("A"))})
    first = runner.run(ws, "toy", "mock-a", "quick", log=lambda *_: None)
    assert calls["n"] == 32
    bench = ws_dir / "benches" / "toy.toml"
    bench.write_text(bench.read_text().replace('scorer = "mcq_letter"', 'scorer = "says_a"'))
    import pytest
    with pytest.raises(config.ConfigError, match="not confirmed"):   # a new scorer changes results
        runner.run(ws, "toy", "mock-a", "quick", log=lambda *_: None)
    assert cli.main(["confirm", "-b", "toy", "-p", "direct", "--said", "try says_a (test)"]) == 0
    lines = []
    second = runner.run(ws, "toy", "mock-a", "quick", log=lines.append)
    assert second != first and calls["n"] == 32                  # new run, zero model calls
    assert "32 re-scored with the current scorer" in lines[0]
    preds = [json.loads(x) for x in (second / "predictions.jsonl").read_text().splitlines()]
    assert all(p["correct"] == int(p["response"].strip().startswith("A")) for p in preds)


def test_card_drafts_and_indexes_an_experiment(ws_dir, capsys):
    cli.main(["freeze", "toy"])
    cli.main(["run", "-b", "toy", "-m", "mock-a,mock-b", "-s", "quick"])
    assert cli.main(["card", "Does mock-b beat mock-a?", "mock-a-quick", "mock-b-quick"]) == 0
    cards = sorted((ws_dir / "experiments").glob("EXP-001-*.md"))
    assert [c.name for c in cards] == ["EXP-001-does-mock-b-beat-mock-a.md"]
    text = cards[0].read_text()
    assert "exact McNemar" in text and "| stratum |" in text and "## Conclusion" in text
    index = (ws_dir / "experiments" / "INDEX.md").read_text()
    assert "[EXP-001](EXP-001-does-mock-b-beat-mock-a.md)" in index and "pts" in index
    cli.main(["card", "第二个问题", "mock-a-quick"])
    assert (ws_dir / "experiments" / "EXP-002-第二个问题.md").exists()


def test_adopt_existing_splits(ws_dir, capsys):
    """A bench may reuse sample sets frozen earlier (`manifests = <dir>`, `freeze --adopt`)."""
    import json
    assert cli.main(["freeze", "toy"]) == 0
    legacy = ws_dir / "legacy/toy/v1"
    legacy.mkdir(parents=True)
    for f in (ws_dir / "manifests/toy").glob("*.jsonl"):             # older tool: no `group` field
        rows = [json.loads(x) for x in f.read_text().splitlines()]
        (legacy / f.name).write_text("".join(json.dumps({k: v for k, v in r.items() if k != "group"}) + "\n" for r in rows))
    spec = (ws_dir / "benches/toy.toml").read_text().replace('name = "toy"', 'name = "old"\nmanifests = "legacy/toy/v1"')
    (ws_dir / "benches/old.toml").write_text(spec)
    assert cli.main(["freeze", "old"]) == 2                          # never re-drawn
    assert cli.main(["freeze", "old", "--adopt"]) == 0
    assert (legacy / "SHA256SUMS").exists() and not (ws_dir / "manifests/old").exists()
    assert cli.main(["freeze", "old", "--adopt"]) == 2               # already adopted: needs --force
    ws = config.load()
    from vexp import manifests
    assert [r["sample_id"] for r in manifests.load(ws, "old", "quick")] == \
           [r["sample_id"] for r in manifests.load(ws, "toy", "quick")]
    assert manifests.verify(ws, "old") == []
    assert cli.main(["run", "-b", "old", "-m", "mock-a", "-s", "smoke"]) == 0
    q = legacy / "quick.jsonl"
    q.write_text(q.read_text().splitlines()[1] + "\n")              # edited after adoption
    assert manifests.verify(ws, "old")
