import os

import pytest

from vexp import scaffold


@pytest.fixture
def ws_dir(tmp_path, monkeypatch):
    """A fresh example workspace; cwd is inside it, env overrides cleared."""
    d = tmp_path / "ws"
    scaffold.init(d, project="demo", example=True)
    cfg = d / "vexp.toml"
    cfg.write_text(cfg.read_text().replace("concurrency = 8\n", "concurrency = 8\nretry_backoff_s = 0\n"))
    for k in ("VEXP_WORKSPACE", "VEXP_SITE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(d)
    return d
