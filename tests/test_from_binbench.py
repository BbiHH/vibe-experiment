"""Generic pieces extracted from binbench: official scorers, LLM judge with cache, group cap,
multi-file data, model `like`, cluster bootstrap, empty-output check."""
import json

import pytest

from vexp import analysis, cli, config, manifests, models, runner, stats
from vexp.io import stable_hash
from vexp.registry import SCORERS


# ---------------------------------------------------------------- official scorers

def test_mmlupro_regex():
    s, spec = {"answer": "C", "options": list("ABCDEFGHIJ")}, {}
    assert SCORERS["mmlupro_regex"]("so the answer is (C).", s, spec)["correct"] == 1
    assert SCORERS["mmlupro_regex"]("Answer: B", s, spec)["correct"] == 0
    assert SCORERS["mmlupro_regex"]("I think D", s, spec)["parsed"] == "D"
    assert SCORERS["mmlupro_regex"]("no idea", s, spec)["parse_status"] == "unparsed"


def test_mmmu_mcq():
    s, spec = {"answer": "B", "options": ["red apple", "green pear", "blue sky"]}, {}
    assert SCORERS["mmmu_mcq"]("(B)", s, spec)["correct"] == 1
    assert SCORERS["mmmu_mcq"]("I would say the fruit here is a green pear, clearly.", s, spec)["parsed"] == "B"
    assert SCORERS["mmmu_mcq"]("hmm", s, spec)["parse_status"] == "unparsed"


def test_anls():
    s = {"answer": ["New York", "NYC"]}
    exact = SCORERS["anls"]("new  york", s, {})
    assert exact["correct"] == 1 and exact["score"] == 1.0
    near = SCORERS["anls"]("New Yrk", s, {})
    assert near["correct"] == 0 and 0.5 < near["score"] < 1
    assert SCORERS["anls"]("Boston", s, {})["score"] == 0.0


def test_mathvista():
    mc = {"question_type": "multi_choice", "answer_type": "text", "choices": ["3", "4", "5"], "answer": "4"}
    assert SCORERS["mathvista"]("<answer>B</answer>", mc, {})["correct"] == 1
    assert SCORERS["mathvista"]("I am not sure which one it is", mc, {})["parse_status"] == "unparsed"
    fl = {"question_type": "free_form", "answer_type": "float", "precision": 1, "answer": "2.5"}
    assert SCORERS["mathvista"]("<answer>2.50</answer>", fl, {})["correct"] == 1


# ---------------------------------------------------------------- LLM judge

PLUGIN = '''import re
from vexp import register_model_kind

CALLS = {"bot": 0, "judge": 0}
STATE = {"judge_down": False}

@register_model_kind("cap_bot")
def cap_bot(spec):
    def call(prompt, extra):
        CALLS["bot"] += 1
        i = int(extra["_sample"]["id"][1:])
        assert "city" not in extra["_sample"]  # the gold answer is never shown to the model
        city = extra["_sample"]["country"].replace("land", "city")
        return {"text": "<answer>" + (city.upper() if i % 3 else "Paris") + "</answer>"}
    return call

@register_model_kind("fake_judge")
def fake_judge(spec):
    def call(prompt, extra):
        if STATE["judge_down"]:
            raise ConnectionError("judge down")
        CALLS["judge"] += 1
        gold = re.search(r"Gold: (.*)", prompt).group(1).strip().lower()
        pred = re.search(r"Pred: (.*)", prompt).group(1).strip().lower()
        return {"text": "Score: " + ("1" if gold == pred else "0")}
    return call
'''

JUDGE_BENCH = '''data = "datasets/cap/data.jsonl"
answer_key = "city"
scorer = "llm_judge"

[judge]
model = "judge"
prompt = """Gold: {gold}
Pred: {prediction}"""
extract = "<answer>(.*?)</answer>"

[protocols.direct]
prompt = "Capital of {country}? Reply as <answer>city</answer>."
'''


def _setup_judge(ws_dir):
    ws = config.load()
    rows = [{"id": f"c{i}", "country": f"land{i}", "city": f"city{i}"} for i in range(150)]
    p = ws.site.storage / "datasets/cap/data.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    (ws_dir / "benches/cap.toml").write_text(JUDGE_BENCH)
    (ws_dir / "plugins/judge_fakes.py").write_text(PLUGIN)
    (ws_dir / "models/bot.toml").write_text('kind = "cap_bot"\nmodel = "bot"\n')
    (ws_dir / "models/judge.toml").write_text('kind = "fake_judge"\nmodel = "judge-v1"\n')
    assert cli.main(["freeze", "cap"]) == 0
    assert cli.main(["confirm", "-b", "cap", "-m", "bot,judge", "--said", "ok (test)"]) == 0
    import sys
    return ws, sys.modules["vexp_plugin_judge_fakes"]


def test_llm_judge_scores_caches_and_survives_outage(ws_dir, monkeypatch):
    ws, fakes = _setup_judge(ws_dir)
    assert cli.main(["run", "-b", "cap", "-m", "bot", "-s", "quick"]) == 0
    run = [r for r in analysis.all_runs(ws) if r["bench"] == "cap"][0]
    assert run["metrics"]["n_scored"] == 32 and 0 < run["metrics"]["accuracy"] < 1
    assert run["judge"]["model"] == "judge"
    assert list((ws.site.storage / "judge_cache").glob("judge-*.jsonl"))
    judged = fakes.CALLS["judge"]

    # same outputs re-scored under a changed bench spec: every verdict comes from the cache
    monkeypatch.setenv("VEXP_JUDGE_OFFLINE", "1")
    (ws_dir / "benches/cap.toml").write_text(JUDGE_BENCH + 'answer_note = "v2"\n')
    assert cli.main(["confirm", "-b", "cap", "--said", "ok (test)"]) == 0
    assert cli.main(["run", "-b", "cap", "-m", "bot", "-s", "quick"]) == 0
    assert fakes.CALLS["judge"] == judged
    monkeypatch.delenv("VEXP_JUDGE_OFFLINE")

    # judge down while climbing: new samples are errors that keep their output ...
    fakes.STATE["judge_down"] = True
    monkeypatch.setattr("vexp.judge.time.sleep", lambda s: None)
    cli.main(["run", "-b", "cap", "-m", "bot", "-s", "standard"])
    std = [r for r in analysis.all_runs(ws) if r["split"] == "standard"][0]
    assert std["metrics"]["n_error"] == 32
    bot_calls = fakes.CALLS["bot"]
    # ... and are re-scored on resume without calling the model again
    fakes.STATE["judge_down"] = False
    assert cli.main(["run", "-b", "cap", "-m", "bot", "-s", "standard"]) == 0
    std = [r for r in analysis.all_runs(ws) if r["split"] == "standard"][0]
    assert std["metrics"]["n_error"] == 0 and std["metrics"]["n_scored"] == 64
    assert fakes.CALLS["bot"] == bot_calls

    # the judge model is part of the run id
    before = runner.run_id_for(ws, "cap", "bot", "quick")[0]
    (ws_dir / "models/judge.toml").write_text('kind = "fake_judge"\nmodel = "judge-v2"\n')
    assert runner.run_id_for(ws, "cap", "bot", "quick")[0] != before


def test_run_id_v2_ignores_provenance_docs_and_other_protocols():
    base = {"data": "d.jsonl", "scorer": "mcq_letter", "protocols": {"direct": {"prompt": "{q}"}, "cot": {"prompt": "a"}}}
    m = {"_identity": "m"}
    rid = runner.run_identity(base, "direct", m, "x")
    for change in ({"source": {"license": "mit"}}, {"method": {"reference": "official"}}, {"budgets": {"quick": 16}},
                   {"protocols": {"direct": {"prompt": "{q}"}, "cot": {"prompt": "b"}}}):
        assert runner.run_identity({**base, **change}, "direct", m, "x") == rid, change
    for change in ({"data": "e.jsonl"}, {"scorer": "exact_match"}, {"protocols": {"direct": {"prompt": "{q}!"}}}):
        assert runner.run_identity({**base, **change}, "direct", m, "x") != rid, change
    assert runner.run_identity(base, "direct", m, "x", "judge-id") != rid


# ---------------------------------------------------------------- data, models, stats, checks

def test_group_cap_and_multi_file_data(ws_dir):
    ws = config.load()
    d = ws.site.storage / "datasets/img"
    d.mkdir(parents=True, exist_ok=True)
    for part, rng in (("a", range(0, 100)), ("b", range(100, 200))):
        (d / f"{part}.jsonl").write_text("".join(
            json.dumps({"id": f"q{i}", "image_id": f"img{i // 10}", "question": "?", "answer": "A",
                        "options": ["x", "y"]}) + "\n" for i in rng))
    (ws_dir / "benches/img.toml").write_text(
        'data = ["datasets/img/a.jsonl", "datasets/img/b.jsonl"]\ngroup_key = "image_id"\nmax_per_group = 2\n'
        'scorer = "mcq_letter"\nholdout = 0\n[protocols.direct]\nprompt = "{question}"\n')
    rep = manifests.freeze(ws, "img")
    assert rep["group_cap"] == {"max_per_group": 2, "excluded": 160}
    full = manifests.load(ws, "img", "full")
    assert len(full) == 40


def test_model_like(ws_dir):
    ws = config.load()
    (ws_dir / "models/base.toml").write_text('kind = "openai"\nmodel = "org/base"\ntemperature = 0.0\nmax_tokens = 512\n')
    (ws_dir / "models/ckpt.toml").write_text('like = "base"\nmodel = "org/ckpt-1200"\n')
    s = models.load_spec(ws, "ckpt")
    assert s["model"] == "org/ckpt-1200" and s["max_tokens"] == 512 and s["name"] == "ckpt" and "like" not in s
    assert s["_identity"] != models.load_spec(ws, "base")["_identity"]
    (ws_dir / "models/base.toml").write_text('like = "ckpt"\n')
    with pytest.raises(config.ConfigError, match="loops"):
        models.load_spec(ws, "ckpt")


def test_cluster_bootstrap():
    same = stats.cluster_bootstrap_delta({f"g{i}": [0, 0] for i in range(20)})
    assert same["lo"] == same["hi"] == 0
    better = stats.cluster_bootstrap_delta({f"g{i}": [1, 1, 0] for i in range(30)})
    assert better["lo"] > 0 and better["n_groups"] == 30
    assert stats.cluster_bootstrap_delta({"g": [1]})["lo"] is None


def test_compare_adds_cluster_ci_and_empty_check(ws_dir, capsys):
    ws = config.load()
    data = ws.site.storage / "datasets/toy/data.jsonl"
    rows = [json.loads(l) for l in data.read_text().splitlines()]
    data.write_text("".join(json.dumps({**r, "image_id": f"img{i // 4}"}) + "\n" for i, r in enumerate(rows)))
    toy = ws_dir / "benches/toy.toml"
    toy.write_text(toy.read_text().replace('data = "', 'group_key = "image_id"\ndata = "', 1))
    assert cli.main(["freeze", "toy", "--force"]) == 0
    assert cli.main(["confirm", "-b", "toy", "--said", "ok (test)"]) == 0
    assert cli.main(["run", "-b", "toy", "-m", "mock-a,mock-b", "-s", "quick"]) == 0
    runs = sorted(r["run_id"] for r in analysis.all_runs(ws))
    capsys.readouterr()
    assert cli.main(["compare", runs[0], runs[1]]) == 0
    assert "cluster bootstrap 95% CI" in capsys.readouterr().out
    assert cli.main(["check", runs[0]]) in (0, 1)
    assert "empty_output" in capsys.readouterr().out
