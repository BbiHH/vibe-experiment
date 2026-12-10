"""Fixes from the pre-release review: answer bias on numbers, bench seed, gold in a prompt,
smoke runs in cards, data changed after freeze, small-data warnings."""
import json

from vexp import checks, cli, config


def test_answer_bias_treats_numbers_alike(ws_dir):
    preds = [{"status": "ok", "parsed": 94.0, "gold": "94"} for _ in range(10)]
    f = checks._answer_bias(config.load(), {}, preds)
    assert "gold share 100%" in f.message and f.level == "PASS"


def test_bench_seed_is_used_by_freeze(ws_dir):
    cli.main(["freeze", "toy"])
    a = (ws_dir / "manifests/toy/quick.jsonl").read_text()
    p = ws_dir / "benches/toy.toml"
    p.write_text("seed = 7\n" + p.read_text())
    cli.main(["freeze", "toy", "--force"])
    rep = json.loads((ws_dir / "manifests/toy/report.json").read_text())
    assert rep["seed"] == 7 and (ws_dir / "manifests/toy/quick.jsonl").read_text() != a


def test_preview_fails_when_prompt_shows_gold(ws_dir, capsys):
    p = ws_dir / "benches/toy.toml"
    p.write_text(p.read_text().replace('prompt = """Question: {question}', 'prompt = """Question: {question} (answer: {answer})', 1))
    cli.main(["preview", "toy", "-n", "1"])
    assert "FAIL  render" in capsys.readouterr().out


def test_card_refuses_smoke_runs(ws_dir, capsys):
    cli.main(["freeze", "toy"])
    cli.main(["run", "-b", "toy", "-m", "mock-a,mock-b", "-s", "smoke"])
    capsys.readouterr()
    assert cli.main(["card", "smoke test", "mock-a-smoke", "mock-b-smoke"]) == 2
    assert "not results" in capsys.readouterr().err


def test_dry_run_reports_data_changed_after_freeze(ws_dir, capsys):
    cli.main(["freeze", "toy"])
    ws = config.load()
    data = ws.resolve_data("datasets/toy/data.jsonl")
    rows = data.read_text().splitlines()
    data.write_text("\n".join(rows[len(rows) // 2:]) + "\n")
    capsys.readouterr()
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "quick", "--dry-run"]) == 2
    assert "data changed after freeze" in capsys.readouterr().err


def test_small_data_warnings(ws_dir, capsys):
    ws = config.load()
    data = ws.resolve_data("datasets/toy/data.jsonl")
    data.write_text("\n".join(data.read_text().splitlines()[:20]) + "\n")
    cli.main(["freeze", "toy"])
    out = capsys.readouterr().out
    assert "holdout is empty" in out and "adds no samples" in out
