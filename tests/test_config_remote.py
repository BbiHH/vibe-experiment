import pytest

from vexp import config, remote


def _add_gpu_site(ws_dir):
    p = ws_dir / "vexp.toml"
    p.write_text(p.read_text() + '\n[sites.gpu]\nhost = "my-gpu-box"\nworkspace = "/abs/ws dir"\nstorage = "/abs/storage"\ngpu_limit = 4\n')


def test_sites_and_write_roots(ws_dir, monkeypatch):
    _add_gpu_site(ws_dir)
    ws = config.load()
    assert ws.site.name == "local" and ws.site.host is None
    assert ws.write_roots() == [ws_dir.resolve(), (ws_dir / "storage").resolve()]
    monkeypatch.setenv("VEXP_SITE", "gpu")
    ws = config.load()
    assert ws.site.host == "my-gpu-box" and str(ws.storage) == "/abs/storage"
    monkeypatch.setenv("VEXP_SITE", "nope")
    with pytest.raises(config.ConfigError):
        config.load()


def test_workspace_from_env(ws_dir, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(config.ConfigError):
        config.load()
    monkeypatch.setenv("VEXP_WORKSPACE", str(ws_dir))
    assert config.load().root == ws_dir


def test_remote_command_is_narrow(ws_dir):
    _add_gpu_site(ws_dir)
    ws = config.load()
    cmd = remote.build(ws, "gpu", ["run", "-b", "toy", "-m", "x; rm -rf /"])
    assert cmd[:5] == ["ssh", "-o", "BatchMode=yes", "-o", "ClearAllForwardings=yes"]
    assert cmd[5] == "my-gpu-box"
    assert cmd[6].startswith("cd '/abs/ws dir' && VEXP_SITE=gpu vexp run")
    assert "'x; rm -rf /'" in cmd[6]                      # quoted, not executed
    for bad in (["init", "x"], ["fetch", "a"], []):
        with pytest.raises(config.ConfigError):
            remote.build(ws, "gpu", bad)
    with pytest.raises(config.ConfigError):
        remote.build(ws, "local", ["runs"])                # no host
    d = remote.build(ws, "gpu", ["run", "-b", "toy", "-m", "m"], detach=True)
    assert "tmux new-session -d" in d[6] and "/abs/storage/logs" in d[6]


def test_site_vexp_command(ws_dir, monkeypatch):
    _add_gpu_site(ws_dir)
    assert config.load().sites()["gpu"].vexp is None             # unset: `vexp` on the host's PATH
    p = ws_dir / "vexp.toml"
    p.write_text(p.read_text().replace('gpu_limit = 4\n', 'gpu_limit = 4\nvexp = "/abs/my env/bin/vexp"\n'))
    ws = config.load()
    assert ws.sites()["gpu"].vexp == "/abs/my env/bin/vexp" and "vexp" not in ws.sites()["gpu"].extra
    cmd = remote.build(ws, "gpu", ["doctor"])
    assert cmd[6] == "cd '/abs/ws dir' && VEXP_SITE=gpu '/abs/my env/bin/vexp' doctor"
    d = remote.build(ws, "gpu", ["run", "-b", "toy"], detach=True)
    assert "'/abs/my env/bin/vexp'" in d[6]                     # quoted inside the tmux command too
