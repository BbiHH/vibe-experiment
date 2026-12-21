"""Plugin extension options: model-kind identity keys, a model's trace kept in predictions (also on reuse),
and scorers that declare they call a judge (preview skips their self-check)."""
import json

from vexp import cli, config, manual, models, runner
from vexp.io import read_jsonl, stable_hash

PLUGIN = '''
from vexp import register_model_kind, register_scorer
from vexp.registry import MODEL_KINDS, SCORERS
for k in ("routed", "plain_kind"):
    MODEL_KINDS.pop(k, None)
SCORERS.pop("my_judge", None)


@register_model_kind("routed", identity_keys=("threshold", "mode"))
def routed(spec):
    def call(prompt, extra):
        return {"text": "Answer: A", "trace": {"p_trigger": 0.7, "inspected": True, "threshold": spec.get("threshold")}}
    return call


@register_model_kind("plain_kind")
def plain(spec):
    return lambda prompt, extra: {"text": "Answer: A", "trace": "not a dict: dropped"}


@register_scorer("my_judge", uses_judge=True)
def my_judge(response, sample, spec):
    raise RuntimeError("would call a judge")
'''


def _setup(ws_dir):
    (ws_dir / "plugins").mkdir(exist_ok=True)
    (ws_dir / "plugins/ext.py").write_text(PLUGIN)
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text().replace('mode = "record"', 'mode = "off"'))
    (ws_dir / "models/r.toml").write_text('kind = "routed"\nthreshold = 0.5\n')
    (ws_dir / "models/p.toml").write_text('kind = "plain_kind"\nmode = "x"\n')
    cli.main(["freeze", "toy"])
    return config.load()


def _rid(ws, m):
    return runner.run_id_for(ws, "toy", m, "smoke", None)[0]


def test_identity_keys_join_the_identity_only_for_their_kind(ws_dir):
    ws = _setup(ws_dir)
    a = models.load_spec(ws, "r")["_identity"]
    rid_a = _rid(ws, "r")
    (ws_dir / "models/r.toml").write_text('kind = "routed"\nthreshold = 0.6\n')
    assert models.load_spec(config.load(), "r")["_identity"] != a and _rid(config.load(), "r") != rid_a
    (ws_dir / "models/r.toml").write_text('kind = "routed"\nthreshold = 0.5\nmode = "fast"\n')
    assert models.load_spec(config.load(), "r")["_identity"] not in (a,)
    # a kind without identity_keys: `mode` is not identity, and the hash is the old formula
    p = models.load_spec(config.load(), "p")
    assert p["_identity"] == stable_hash({"kind": "plain_kind"})
    # built-in kinds keep their ids
    m = models.load_spec(config.load(), "mock-a")
    keys = ("kind", "model", "accuracy", "temperature", "top_p", "max_tokens", "seed", "system")
    assert m["_identity"] == stable_hash({k: m.get(k) for k in keys if k in m})


def test_model_trace_is_kept_in_predictions_and_on_reuse(ws_dir):
    ws = _setup(ws_dir)
    assert cli.main(["run", "-b", "toy", "-m", "r", "-s", "smoke"]) in (0, 1)
    recs = list(read_jsonl(ws.runs_dir / _rid(ws, "r") / "predictions.jsonl"))
    assert recs and all(r["model_trace"]["p_trigger"] == 0.7 for r in recs)
    assert cli.main(["run", "-b", "toy", "-m", "p", "-s", "smoke"]) in (0, 1)
    assert all("model_trace" not in r for r in read_jsonl(ws.runs_dir / _rid(ws, "p") / "predictions.jsonl"))
    # climbing to the next rung reuses the smoke outputs (same identity + same input): the trace comes along
    assert cli.main(["run", "-b", "toy", "-m", "r", "-s", "quick"]) in (0, 1)
    quick = list(read_jsonl(ws.runs_dir / runner.run_id_for(ws, "toy", "r", "quick", None)[0] / "predictions.jsonl"))
    reused = [r for r in quick if r.get("reused_from")]
    assert reused and all(r["model_trace"]["inspected"] is True for r in reused)


def test_judge_scorer_self_check_is_skipped(ws_dir):
    ws = _setup(ws_dir)
    spec = (ws_dir / "benches/toy.toml").read_text()
    import re
    (ws_dir / "benches/toy.toml").write_text(re.sub(r'(?m)^scorer = .*$', 'scorer = "my_judge"', spec, count=1))
    p = manual.preview(config.load(), "toy", n=1)
    assert p["scorer_check"]["level"] == "SKIP" and "my_judge" in p["scorer_check"]["message"]
    from vexp.registry import JUDGE_SCORERS
    assert "llm_judge" in JUDGE_SCORERS
    json.dumps(p["scorer_check"])
