"""Project-level configuration: phases and gates, prepare steps, saved plans, preview and the
evaluation manual."""
import json

from vexp import cli, config


def _phases(ws_dir):
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text() + '\n[phases]\norder = ["setup", "calibration", "main"]\nresults_from = "main"\n')


def test_phases_gate_result_runs(ws_dir, capsys):
    _phases(ws_dir)
    cli.main(["freeze", "toy"])
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "standard"]) == 0   # iteration is fine
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "validation"]) == 2
    assert "wait for phase 'main'" in capsys.readouterr().err
    assert cli.main(["gate", "pass"]) == 2                                          # needs the user's words
    assert cli.main(["gate", "pass", "--said", "setup looks right"]) == 0
    assert cli.main(["gate", "pass", "--said", "calibration ok, go to main runs"]) == 0
    capsys.readouterr()
    assert cli.main(["gate"]) == 0
    assert "[main]" in capsys.readouterr().out
    assert cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "validation"]) == 0
    assert "calibration ok" in (ws_dir / "DECISIONS.md").read_text()


PREP = '''import json
from vexp import register_prepare

@register_prepare("csv_to_jsonl")
def csv_to_jsonl(ws, spec, args):
    raw = ws.resolve_data(args["raw"])
    out = ws.resolve_data(spec["data"])
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = [l.split(",") for l in raw.read_text().splitlines()[1:]]
    out.write_text("".join(json.dumps({"id": i, "question": q, "answer": a}) + "\\n" for i, q, a in rows))
    return {"files": [str(out)]}
'''


def test_prepare_step(ws_dir, capsys):
    ws = config.load()
    raw = ws.site.storage / "raw/qa.csv"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text("id,question,answer\n" + "".join(f"q{i},What is {i}+1?,{i + 1}\n" for i in range(50)))
    (ws_dir / "plugins/prep.py").write_text(PREP)
    (ws_dir / "benches/qa.toml").write_text(
        'data = "datasets/qa/data.jsonl"\nscorer = "numeric"\nprepare = "csv_to_jsonl"\n'
        '[prepare_args]\nraw = "raw/qa.csv"\n[protocols.direct]\nprompt = "{question}"\n')
    assert cli.main(["prepare", "qa"]) == 0
    rec = json.loads((ws.site.storage / "datasets/qa/PREPARED-qa.json").read_text())
    assert rec["rows"] == 50 and rec["step"] == "csv_to_jsonl"
    assert cli.main(["preview", "qa", "-n", "1"]) == 0
    out = capsys.readouterr().out
    assert "What is" in out and "PASS  scorer_check" in out


def test_plans(ws_dir, capsys):
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text() + '\n[plans.both]\nbench = "toy"\nmodel = ["mock-a", "mock-b"]\nsplit = "quick"\n')
    cli.main(["freeze", "toy"])
    capsys.readouterr()
    assert cli.main(["run", "--plan", "both", "--dry-run"]) == 0
    assert "2 run(s), 64 model call(s)" in capsys.readouterr().out
    assert cli.main(["run", "--plan", "nope"]) == 2
    assert cli.main(["run", "-b", "toy"]) == 2


def test_preview_flags_a_wrong_answer_key(ws_dir, capsys):
    p = ws_dir / "benches/toy.toml"
    p.write_text(p.read_text().replace('answer_key = "answer"', 'answer_key = "category"'))
    cli.main(["preview", "toy"])
    assert "WARN  scorer_check" in capsys.readouterr().out


def test_manual_keeps_the_researchers_part(ws_dir):
    cli.main(["freeze", "toy"])
    cli.main(["run", "-b", "toy", "-m", "mock-a", "-s", "quick"])
    assert cli.main(["manual", "toy"]) == 0
    md = ws_dir / "benches/toy.md"
    text = md.read_text()
    assert "## Protocols" in text and "| quick | 32 |" in text and "toy-direct-mock-a-quick" in text
    md.write_text(text.replace("<!-- One paragraph, written by the researcher", "Arithmetic sanity bench.\n<!--"))
    cli.main(["manual", "toy"])
    assert "Arithmetic sanity bench." in md.read_text()


def test_rules_update_keeps_project_rules_and_doctor_prompts(ws_dir, capsys):
    from vexp import scaffold
    p = ws_dir / "AGENTS.md"
    cli.main(["doctor"])
    assert "project rules still empty" in capsys.readouterr().out
    text = p.read_text().replace(f"vexp:core-rules v{scaffold.CORE_RULES_VERSION}", "vexp:core-rules v1")
    text = text.replace("### Experiment rules\n", "### Experiment rules\n- Decoding: temperature 0 everywhere.\n")
    p.write_text(text)
    cli.main(["doctor"])
    assert "rules --update" in capsys.readouterr().out
    assert cli.main(["rules", "--update"]) == 0
    new = p.read_text()
    assert f"vexp:core-rules v{scaffold.CORE_RULES_VERSION}" in new and "temperature 0 everywhere" in new
    assert scaffold.project_rules(new) == ["- Decoding: temperature 0 everywhere."]
    capsys.readouterr()
    cli.main(["doctor"])
    assert "1 project rule line(s)" in capsys.readouterr().out
    cli.main(["rules", "--update"])
    assert capsys.readouterr().out.startswith("current")


def test_init_in_an_existing_project_keeps_its_files(tmp_path):
    from vexp import scaffold
    d = tmp_path / "proj"
    d.mkdir()
    (d / "AGENTS.md").write_text("# AGENTS.md — proj\n\n- Always use bf16.\n")
    (d / "RUNLOG.md").write_text("old log\n")
    (d / "CLAUDE.md").write_text("Be brief.\n")
    (d / ".gitignore").write_text("node_modules/\n*.pyc\n")
    (d / "README.md").write_text("mine\n")
    before_files = {f: f.read_text() for f in d.iterdir()}
    plan = scaffold.init(d, dry_run=True)                               # writes nothing
    assert {f: f.read_text() for f in d.iterdir()} == before_files
    assert "vexp.toml (new)" in plan and any(x.startswith("AGENTS.md (kept; core rules added") for x in plan)
    out = scaffold.init(d)
    agents = (d / "AGENTS.md").read_text()
    assert agents.startswith("# AGENTS.md — proj\n") and "vexp:core-rules v" in agents
    assert agents.index("vexp:core-rules") < agents.index("## Project rules") < agents.index("Always use bf16")
    assert scaffold.project_rules(agents) == ["- Always use bf16."]
    assert (d / "RUNLOG.md").read_text() == "old log\n" and (d / "README.md").read_text() == "mine\n"
    assert (d / "CLAUDE.md").read_text() == "Be brief.\n\n@AGENTS.md\n"
    gi = (d / ".gitignore").read_text()
    assert gi.startswith("node_modules/\n*.pyc\n") and "storage/" in gi and gi.count("*.pyc") == 1
    assert (d / "vexp.toml").exists() and any(o.startswith("RUNLOG.md (kept") for o in out)
    import pytest
    with pytest.raises(config.ConfigError):
        scaffold.init(d)                                                  # vexp.toml exists
    before = (d / "AGENTS.md").read_text()
    (d / "vexp.toml").unlink()
    scaffold.init(d)                                                      # core block not added twice
    assert (d / "AGENTS.md").read_text() == before
