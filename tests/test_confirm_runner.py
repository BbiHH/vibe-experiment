"""Researcher confirmation (enforced by run) and the generic runner behaviours: dry run, retries,
lock, gold hidden from models, workspace commit."""
import json

import pytest

from vexp import analysis, cli, config, confirm, runner


def _toy_changed(ws_dir, old='Answer with the option', new='Reply with the option'):
    p = ws_dir / "benches/toy.toml"
    p.write_text(p.read_text().replace(old, new, 1))


def test_example_is_preconfirmed_and_changes_need_a_new_yes(ws_dir, capsys):
    cli.main(["freeze", "toy"])
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "quick"]) == 0
    _toy_changed(ws_dir)
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "quick"]) == 2
    assert "not confirmed by the researcher: bench toy" in capsys.readouterr().err
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "smoke"]) == 0     # smoke needs no yes
    assert cli.main(["confirm", "--list"]) == 0
    assert "CHANGED since confirmed" in capsys.readouterr().out


def test_record_mode_needs_the_users_words(ws_dir, capsys):
    cli.main(["freeze", "toy"])
    _toy_changed(ws_dir)
    assert cli.main(["confirm", "-b", "toy", "-p", "direct"]) == 2
    assert "own words" in capsys.readouterr().err
    assert cli.main(["confirm", "-b", "toy", "-p", "direct", "--show"]) == 0
    shown = capsys.readouterr().out
    assert "prompt" in shown and "sampling" in shown and "NOT confirmed" in shown
    assert cli.main(["confirm", "-b", "toy", "-p", "direct", "--said", "好，按这个跑"]) == 0
    assert "好，按这个跑" in (ws_dir / "DECISIONS.md").read_text()
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "quick"]) == 0


def test_tty_mode_refuses_agents(ws_dir, capsys):
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text().replace('mode = "record"', 'mode = "tty"'))
    _toy_changed(ws_dir)
    assert cli.main(["confirm", "-b", "toy", "--said", "the agent says yes"]) == 2
    assert "only a person at a terminal" in capsys.readouterr().err


def test_off_mode_and_doctor(ws_dir, capsys):
    _toy_changed(ws_dir)
    cli.main(["doctor"])
    assert "not confirmed" in capsys.readouterr().out
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text().replace('mode = "record"', 'mode = "off"'))
    cli.main(["freeze", "toy"])
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "quick"]) == 0
    cli.main(["doctor"])
    assert "mode = off" in capsys.readouterr().out


def test_judge_model_needs_confirmation_too(ws_dir, capsys):
    cli.main(["freeze", "toy"])
    (ws_dir / "models/grader.toml").write_text('kind = "mock"\nmodel = "grader"\n')
    p = ws_dir / "benches/toy.toml"
    p.write_text(p.read_text() + '\n[judge]\nmodel = "grader"\nprompt = "{gold} {prediction}"\n')
    cli.main(["confirm", "-b", "toy", "--said", "ok (test)"])
    ws = config.load()
    miss = confirm.missing(ws, "toy", "direct", "mock-a", "quick")
    assert miss == ["model grader"]


def test_dry_run_runs_nothing(ws_dir, capsys):
    cli.main(["freeze", "toy"])
    cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "quick"])
    capsys.readouterr()
    assert cli.main(["run", "-b", "toy", "-m", "mock-a,mock-b", "-s", "standard", "--dry-run"]) == 0
    out = capsys.readouterr().out
    ws = config.load()
    assert len(analysis.all_runs(ws)) == 1
    assert "| 64 | 0 | 32 | 32 |" in out          # mock-a: 32 reusable from quick, 32 to call
    assert "| 64 | 0 | 0 | 64 |" in out           # mock-b: everything to call
    assert "96 model call(s)" in out


PLUGIN = '''from vexp import register_model_kind
SEEN = []
FAILS = {}

@register_model_kind("flaky")
def flaky(spec):
    def call(prompt, extra):
        sid = extra["_sample"]["sample_id"]
        SEEN.append(dict(extra["_sample"]))
        FAILS[sid] = FAILS.get(sid, 0) + 1
        if sid.endswith("3") and FAILS[sid] < 2:
            raise TimeoutError("blip")
        return {"text": "Answer: A"}
    return call
'''


def test_retries_hidden_gold_and_provenance(ws_dir):
    import sys
    (ws_dir / "plugins/flaky.py").write_text(PLUGIN)
    (ws_dir / "models/flaky.toml").write_text('kind = "flaky"\nmodel = "flaky"\n')
    cli.main(["freeze", "toy"])
    assert cli.main(["confirm", "-m", "flaky", "--said", "ok (test)"]) == 0
    assert cli.main(["run", "-b", "toy", "-m", "flaky", "-s", "quick"]) == 0
    fakes = sys.modules["vexp_plugin_flaky"]
    assert all("answer" not in s for s in fakes.SEEN)            # gold never reaches the model
    ws = config.load()
    run = analysis.all_runs(ws)[0]
    assert run["metrics"]["n_error"] == 0 and run["metrics"]["n_retried"] > 0
    assert run["run_id_algorithm"] == "run_id_v2" and "workspace_git" in run and run["confirmed"]
    preds = analysis.preds(ws.runs_dir / run["run_id"])
    retried = [p for p in preds if p.get("attempts", 1) > 1]
    assert retried and all(p["failed_attempts"] == ["TimeoutError: blip"] for p in retried)


def test_lock_stops_a_second_process(ws_dir):
    cli.main(["freeze", "toy"])
    ws = config.load()
    rid = runner.run_id_for(ws, "toy", "mock-a", "quick")[0]
    d = ws.runs_dir / rid
    d.mkdir(parents=True)
    import os
    import socket
    (d / ".lock").write_text(json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "since": "now"}))
    with pytest.raises(config.ConfigError, match="already being run"):
        runner.run(ws, "toy", "mock-a", "quick", log=lambda *_: None)
    (d / ".lock").write_text(json.dumps({"pid": 999999, "host": socket.gethostname(), "since": "then"}))
    runner.run(ws, "toy", "mock-a", "quick", log=lambda *_: None)   # stale lock: taken over
    assert not (d / ".lock").exists()
