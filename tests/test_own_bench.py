"""The README's "your bench, your metric" example, verbatim: a home-made JSONL bench, a scorer
plugin, then a stricter metric applied to the same outputs with zero model calls."""
import json

from vexp import cli, config, runner

BENCH = '''data = "datasets/json-probe/data.jsonl"
stratum_key = "category"
answer_key = "keys"
scorer = "json_has_keys"

[protocols.direct]
prompt = "{question}\\nReply with JSON only."
'''

SCORER = '''import json, re
from vexp import register_scorer

def _obj(response):
    m = re.search(r"\\{.*\\}", response, re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except ValueError:
        return None

@register_scorer("json_has_keys")
def json_has_keys(response, sample, spec):
    obj = _obj(response)
    if not isinstance(obj, dict):
        return {"parsed": None, "parse_status": "unparsed", "correct": 0}
    return {"parsed": sorted(obj), "parse_status": "ok", "correct": int(set(sample["keys"]) <= set(obj))}

@register_scorer("json_exact_keys")
def json_exact_keys(response, sample, spec):
    obj = _obj(response)
    if not isinstance(obj, dict):
        return {"parsed": None, "parse_status": "unparsed", "correct": 0}
    return {"parsed": sorted(obj), "parse_status": "ok", "correct": int(set(sample["keys"]) == set(obj))}
'''

FAKE_MODEL = '''from vexp import register_model_kind

@register_model_kind("json_bot")
def json_bot(spec):
    def call(prompt, extra):
        i = int(extra["_sample"]["id"][1:])
        obj = {"name": "x", "age": 1} if i % 3 else {"name": "x", "age": 1, "note": "extra"}
        return {"text": ("sure! " if i % 5 == 0 else "") + (json.dumps(obj) if i % 7 else "no idea")}
    return call
'''


def test_own_bench_and_metric(ws_dir, capsys):
    ws = config.load()
    rows = [{"id": f"j{i}", "category": ["flat", "nested", "list"][i % 3],
             "question": f"Give the user's name and age as JSON: user {i}.", "keys": ["name", "age"]}
            for i in range(200)]
    data = ws.site.storage / "datasets/json-probe/data.jsonl"
    data.parent.mkdir(parents=True, exist_ok=True)
    data.write_text("".join(json.dumps(r) + "\n" for r in rows))
    (ws_dir / "benches/json-probe.toml").write_text(BENCH)
    (ws_dir / "plugins/json_metrics.py").write_text(SCORER)
    (ws_dir / "plugins/json_bot.py").write_text("import json\n" + FAKE_MODEL)
    (ws_dir / "models/json-bot.toml").write_text('kind = "json_bot"\nmodel = "json-bot"\n')

    assert cli.main(["freeze", "json-probe"]) == 0
    assert cli.main(["run", "-b", "json-probe", "-m", "json-bot", "-s", "quick"]) == 2   # not confirmed yet
    assert cli.main(["confirm", "-b", "json-probe", "-m", "json-bot", "--said", "yes, go (test)"]) == 0
    assert cli.main(["run", "-b", "json-probe", "-m", "json-bot", "-s", "quick"]) == 0
    loose = capsys.readouterr().out
    assert "32 to run" in loose
    bench = ws_dir / "benches/json-probe.toml"
    bench.write_text(BENCH.replace('"json_has_keys"', '"json_exact_keys"'))
    assert cli.main(["confirm", "-b", "json-probe", "--said", "use the strict metric (test)"]) == 0
    assert cli.main(["run", "-b", "json-probe", "-m", "json-bot", "-s", "quick"]) == 0
    strict = capsys.readouterr().out
    assert "32 re-scored with the current scorer" in strict and "0 to run" in strict
    accs = [r["metrics"]["accuracy"] for r in __import__("vexp.analysis", fromlist=["x"]).all_runs(ws)]
    assert len(accs) == 2 and min(accs) < max(accs)              # the stricter metric scores lower


def test_readme_snippets_match_this_test():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for name in ("README.md", "README.zh-CN.md"):
        text = (root / name).read_text()
        scorer = text.split("# plugins/json_metrics.py\n")[1].split("```")[0].strip()
        assert scorer in SCORER, name
        bench = text.split("# benches/json-probe.toml\n")[1].split("```")[0]
        assert "\n".join(l.split("  #")[0].rstrip() for l in bench.strip().splitlines()) == BENCH.strip(), name
