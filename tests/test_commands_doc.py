import re
from pathlib import Path

from vexp import cli

DOC = Path(__file__).resolve().parents[1] / "docs" / "COMMANDS.md"


def test_every_verb_documented_and_registered():
    text = DOC.read_text()
    documented = set(re.findall(r"^## `([a-z-]+)`", text, re.M))
    sub = next(a for a in cli.parser()._actions if a.dest == "verb")
    parsed = set(sub.choices)
    assert parsed == set(cli.VERBS), parsed ^ set(cli.VERBS)
    assert documented == parsed, documented ^ parsed


def test_help_renders_for_every_verb(capsys):
    import pytest
    for argv in (["--help"], *([v, "--help"] for v in cli.VERBS)):
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == 0, argv
