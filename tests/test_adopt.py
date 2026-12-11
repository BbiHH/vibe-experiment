"""vexp adopt: a model's runs from before its [serve] table count for its [serve] identity only when the
serving backend vouches for each run and the researcher confirms."""
import json

import pytest

from vexp import adopt, cli, config, models, runner
from vexp.config import ConfigError

BACKEND = '''
import json
from vexp import register_serving
from vexp.registry import SERVING

SERVING.pop("vouch", None)


class Vouch:
    """Vouches for every run except those listed in <storage>/refuse.json."""
    def __init__(self, ws):
        self.root = ws.storage

    def up(self, group, gpus): pass
    def ready(self, group): return {"base_url": "http://x"}
    def down(self, group): pass

    def verify_adopt(self, group, runs):
        p = self.root / "refuse.json"
        refuse = set(json.loads(p.read_text())) if p.exists() else set()
        assert group["serve"]["weights"] == "/w"
        return {m["run_id"]: (m["run_id"] not in refuse, "serve log matches" if m["run_id"] not in refuse
                              else "log shows other settings") for m in runs}


@register_serving("vouch")
def make(ws):
    return Vouch(ws)
'''


@pytest.fixture
def aws(ws_dir):
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text() + '\n[queue]\nserving = "vouch"\n')
    (ws_dir / "plugins").mkdir(exist_ok=True)
    (ws_dir / "plugins/vouch.py").write_text(BACKEND)
    cli.main(["freeze", "toy"])
    return ws_dir


def _run(log):
    ws = config.load()
    runner.run(ws, "toy", "mock-a", "smoke", log=log.append)
    return ws


def _add_serve(ws_dir):
    p = ws_dir / "models/mock-a.toml"
    p.write_text(p.read_text() + '\n[serve]\nweights = "/w"\n')


def _reused(log):
    return next((ln for ln in log if "reused" in ln), "")


def test_adopted_runs_are_reused_after_serve_is_added(aws, capsys):
    log = []
    ws = _run(log)
    old_id = models.load_spec(ws, "mock-a")["_identity"]
    _add_serve(aws)
    ws = config.load()
    spec = models.load_spec(ws, "mock-a")
    assert spec["_identity"] != old_id and adopt.identity_without_serve(spec) == old_id
    assert cli.main(["adopt", "-m", "mock-a", "--show"]) == 0
    assert "runs vouched for  1" in capsys.readouterr().out and not adopt.path(ws).exists()
    assert cli.main(["adopt", "-m", "mock-a"]) == 2        # record mode needs the researcher's words
    assert not adopt.path(ws).exists()
    assert cli.main(["adopt", "-m", "mock-a", "--said", "yes, same server settings"]) == 0
    out = capsys.readouterr().out
    assert "adopted 1 run(s)" in out and "yes, same server settings" in out
    e = adopt.entries(ws)
    assert len(e) == 1 and e[0]["from"] == old_id and e[0]["to"] == spec["_identity"] and len(e[0]["runs"]) == 1
    log = []
    _run(log)
    assert "model outputs reused" in _reused(log)
    assert cli.main(["adopt", "-m", "mock-a", "--show"]) == 0     # nothing left to adopt
    assert "nothing to adopt" in capsys.readouterr().out


def test_without_adoption_the_new_identity_calls_the_model_again(aws):
    _run([])
    _add_serve(aws)
    log = []
    _run(log)
    assert _reused(log) == ""


def test_refused_runs_are_not_adopted(aws, capsys):
    ws = _run([])
    rid = next(p.name for p in ws.runs_dir.iterdir())
    (ws.storage / "refuse.json").write_text(json.dumps([rid]))
    _add_serve(aws)
    assert cli.main(["adopt", "-m", "mock-a", "--said", "ok"]) == 0
    out = capsys.readouterr().out
    assert "refused " + rid in out and "nothing to adopt" in out
    assert adopt.entries(config.load()) == []


def test_other_identities_are_never_candidates(aws):
    _run([])
    p = aws / "models/mock-a.toml"
    p.write_text(p.read_text().replace("accuracy = 0.60", "accuracy = 0.61") + '\n[serve]\nweights = "/w"\n')
    ws = config.load()
    assert adopt.candidates(ws, models.load_spec(ws, "mock-a")) == []


def test_needs_a_serve_table_and_a_vouching_backend(aws, monkeypatch):
    _run([])
    with pytest.raises(ConfigError):
        adopt.check(config.load(), "mock-a")          # no [serve]: identity unchanged
    _add_serve(aws)
    from vexp.registry import SERVING, load_plugins
    load_plugins(aws)

    class NoVerify:
        def __init__(self, ws): pass
    monkeypatch.setitem(SERVING, "vouch", NoVerify)
    with pytest.raises(ConfigError, match="verify_adopt"):
        adopt.check(config.load(), "mock-a")


def test_adopt_runs_where_the_runs_are():
    from vexp import remote
    assert "adopt" in remote.REMOTE_VERBS
