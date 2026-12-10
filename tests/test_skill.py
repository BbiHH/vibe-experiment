import re

import pytest

from vexp import cli, scaffold
from vexp.config import ConfigError


def test_skill_has_frontmatter_and_only_real_verbs():
    text = scaffold.skill_text()
    head = text.split("---")[1]
    assert re.search(r"^name: vexp$", head, re.M)
    assert re.search(r"^description: .{40,}", head, re.M)
    used = set(re.findall(r"vexp (?:--on <site> (?:--detach )?)?([a-z][a-z-]+)", text))
    assert used - {"cli"} <= set(cli.VERBS), used - set(cli.VERBS)


def test_install_writes_each_agent_dir_once(tmp_path):
    out = scaffold.install_skill(tmp_path, ["claude", "codex", "gemini"])
    paths = sorted(p.relative_to(tmp_path).as_posix() for p, _ in out)
    assert paths == [".agents/skills/vexp/SKILL.md", ".claude/skills/vexp/SKILL.md"]
    assert all(s == "wrote" for _, s in out)
    assert all(s == "up to date" for _, s in scaffold.install_skill(tmp_path, ["claude", "codex"]))
    with pytest.raises(ConfigError):
        scaffold.install_skill(tmp_path, ["cursor"])


def test_skill_verb(tmp_path, capsys):
    assert cli.main(["skill"]) == 0
    assert capsys.readouterr().out.startswith("---\nname: vexp")
    assert cli.main(["skill", "--install", "--dir", str(tmp_path), "--agents", "claude"]) == 0
    assert (tmp_path / ".claude/skills/vexp/SKILL.md").exists()
    assert not (tmp_path / ".agents").exists()
