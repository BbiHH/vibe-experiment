"""`vexp assets`: pinned HF downloads into an add-only shared root (fake Hub, no network)."""
import hashlib
import io
import json
import os
import urllib.error

import pytest

from vexp import assets, cli, config
from vexp.config import ConfigError

SHA = "c" * 40
BIG = b"x" * 5000
SMALL = b"hello\n"


def _blob(b: bytes) -> str:
    return hashlib.sha1(f"blob {len(b)}\0".encode() + b).hexdigest()


class Hub:
    """Serves the revision API and resolve/ downloads; records requests and headers."""

    def __init__(self, files: dict[str, bytes], lfs=("data/big.bin",), corrupt=(), cut_once=()):
        self.files, self.lfs, self.corrupt, self.cut_once = files, set(lfs), set(corrupt), set(cut_once)
        self.calls = []

    def siblings(self):
        out = []
        for p, b in self.files.items():
            s = {"rfilename": p, "size": len(b), "blobId": _blob(b)}
            if p in self.lfs:
                s["lfs"] = {"sha256": hashlib.sha256(b).hexdigest(), "size": len(b)}
            out.append(s)
        return out

    def __call__(self, url, headers, timeout=120):
        self.calls.append((url, dict(headers)))
        if "/api/" in url:
            if "/revision/nope" in url:
                raise urllib.error.HTTPError(url, 404, "nf", {}, None)
            return io.BytesIO(json.dumps({"sha": SHA, "siblings": self.siblings()}).encode())
        path = url.split(f"/resolve/{SHA}/", 1)[1]
        body = self.files[path]
        if path in self.corrupt:
            body = b"y" * len(body)
        start = int(headers["Range"].split("=")[1].rstrip("-")) if "Range" in headers else 0
        if path in self.cut_once:
            self.cut_once.discard(path)
            r = io.BytesIO(body[start:start + len(body) // 2])
        else:
            r = io.BytesIO(body[start:])
        r.status = 206 if start else 200
        return r


@pytest.fixture
def ws(ws_dir, tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text().replace("[sites.local]\n", f'[sites.local]\nshared = "{shared}"\n', 1))
    monkeypatch.setattr(assets, "_retry", lambda fn, tries=3: _retry_fast(fn, tries))
    return config.load(), shared


def _retry_fast(fn, tries):
    for i in range(tries):
        try:
            return fn()
        except urllib.error.HTTPError as e:
            raise ConfigError(f"HTTP {e.code}") from None
        except ConnectionError:
            if i == tries - 1:
                raise


def _hub(monkeypatch, **kw):
    h = Hub({"data/big.bin": BIG, "README.md": SMALL}, **kw)
    monkeypatch.setattr(assets, "_open", h)
    return h


def test_add_dataset_moves_into_shared_and_registers(ws, monkeypatch):
    w, shared = ws
    _hub(monkeypatch)
    e = assets.add(w, "org/Data", "dataset", log=lambda *_: None)
    name = f"Data@{SHA[:8]}"
    assert e["status"] == "added" and e["name"] == name
    dst = shared / "datasets" / name
    assert (dst / "data" / "big.bin").read_bytes() == BIG
    # one name only: no copy in the workspace's storage, nothing left in .incoming
    assert os.stat(dst / "data" / "big.bin").st_nlink == 1
    assert not w.storage_path("assets").exists()
    assert not (shared / assets.INCOMING / "datasets" / name).exists()
    assert not os.access(dst, os.W_OK) and not os.access(dst / "data" / "big.bin", os.W_OK)
    reg = json.loads((shared / "ASSETS.json").read_text())
    r = reg["datasets"][name]
    assert r["source"] == "org/Data" and r["revision"] == SHA and r["sha256"]["hf_lfs_match"] == 1
    assert r["sha256"]["hf_blob_match"] == 1 and r["used_by"] == ["demo"] and r["origin"] is None
    lines = (shared / "checksums" / f"datasets__{name}.sha256").read_text().splitlines()
    assert f"{hashlib.sha256(BIG).hexdigest()}  data/big.bin" in lines
    assert all(v == "PASS" for v, *_ in assets.check(w, full=True))


def test_dataset_urls_and_resume(ws, monkeypatch):
    w, shared = ws
    h = _hub(monkeypatch, cut_once={"data/big.bin"})
    assets.add(w, "org/Data", "dataset", log=lambda *_: None)
    gets = [(u, hd) for u, hd in h.calls if "/resolve/" in u and u.endswith("big.bin")]
    assert len(gets) == 2 and "/datasets/org/Data/resolve/" in gets[0][0]
    assert gets[1][1]["Range"] == f"bytes={len(BIG) // 2}-"


def test_model_url_has_no_type_prefix(ws, monkeypatch):
    w, shared = ws
    h = _hub(monkeypatch)
    assets.add(w, "org/Model", "model", name="Model", log=lambda *_: None)
    assert any("/api/models/org/Model/revision/main" in u for u, _ in h.calls)
    assert any(u.split("://", 1)[1].split("/", 1)[1].startswith("org/Model/resolve/") for u, _ in h.calls)
    assert (shared / "models" / "Model" / "README.md").exists()


def test_mismatch_adds_nothing(ws, monkeypatch):
    w, shared = ws
    _hub(monkeypatch, corrupt={"data/big.bin"})
    with pytest.raises(ConfigError, match="checksum"):
        assets.add(w, "org/Data", "dataset", log=lambda *_: None)
    assert not (shared / "datasets").exists() or not any((shared / "datasets").iterdir())
    assert not (shared / "ASSETS.json").exists()
    assert (shared / assets.INCOMING / "datasets").is_dir()  # kept for a resumed attempt


def test_add_only(ws, monkeypatch):
    w, shared = ws
    _hub(monkeypatch)
    assets.add(w, "org/Data", "dataset", name="D", log=lambda *_: None)
    assert assets.add(w, "org/Data", "dataset", name="D", log=lambda *_: None)["status"] == "exists"
    reg = json.loads((shared / "ASSETS.json").read_text())
    reg["datasets"]["D"]["revision"] = "d" * 40
    (shared / "ASSETS.json").write_text(json.dumps(reg))
    with pytest.raises(ConfigError, match="never change"):
        assets.add(w, "org/Data", "dataset", name="D", log=lambda *_: None)


def test_keeps_other_registry_sections(ws, monkeypatch):
    w, shared = ws
    (shared / "ASSETS.json").write_text(json.dumps({"root": str(shared), "envs": {"e": {"path": "x"}}, "datasets": {}}))
    _hub(monkeypatch)
    assets.add(w, "org/Data", "dataset", log=lambda *_: None)
    reg = json.loads((shared / "ASSETS.json").read_text())
    assert reg["envs"] == {"e": {"path": "x"}} and len(reg["datasets"]) == 1


def test_token_only_to_hub_and_dropped_on_cdn_redirect(ws, monkeypatch):
    w, _ = ws
    monkeypatch.setenv("HF_TOKEN", "t0k")
    assert assets._headers("https://huggingface.co/api/x", "t0k")["Authorization"] == "Bearer t0k"
    assert "Authorization" not in assets._headers("https://cdn.example.org/x", "t0k")
    import urllib.request
    req = urllib.request.Request("https://huggingface.co/a", headers={"Authorization": "Bearer t0k"})
    new = assets._NoAuthRedirect().redirect_request(req, None, 302, "Found", {}, "https://cdn.example.org/b")
    assert not new.has_header("Authorization")


def test_check_flags_changed_and_missing(ws, monkeypatch):
    w, shared = ws
    _hub(monkeypatch)
    assets.add(w, "org/Data", "dataset", name="D", log=lambda *_: None)
    f = shared / "datasets" / "D" / "README.md"
    os.chmod(f, 0o644)
    f.write_bytes(b"changed")
    assert [v for v, *_ in assets.check(w, full=True)] == ["FAIL"]
    assert [v for v, *_ in assets.check(w)] == ["PASS"]  # quick check: files present


def test_no_shared_root_is_a_clear_error(ws_dir):
    with pytest.raises(ConfigError, match="shared"):
        assets.shared_root(config.load())


def test_cli_dry_run_and_ls(ws, monkeypatch, capsys):
    w, shared = ws
    _hub(monkeypatch)
    assert cli.main(["assets", "add", "--hf", "org/Data", "--kind", "dataset", "--dry-run"]) == 0
    assert "dry run" in capsys.readouterr().out and not (shared / "ASSETS.json").exists()
    assert cli.main(["assets", "add", "--hf", "org/Data", "--kind", "dataset"]) == 0
    capsys.readouterr()
    assert cli.main(["assets", "ls"]) == 0 and "org/Data" in capsys.readouterr().out
    assert cli.main(["assets", "check"]) == 0 and "PASS" in capsys.readouterr().out
    assert str(shared) in [str(p) for p in config.load().write_roots()]


def test_wrong_revision_is_refused(ws, monkeypatch):
    w, _ = ws
    _hub(monkeypatch)
    with pytest.raises(ConfigError):
        assets.add(w, "org/Data", "dataset", revision="nope", log=lambda *_: None)


def test_assets_runs_on_a_site():
    from vexp import remote
    assert "assets" in remote.REMOTE_VERBS


def test_detach_session_name_has_no_slash(ws_dir):
    from vexp import remote
    p = ws_dir / "vexp.toml"
    p.write_text(p.read_text() + '\n[sites.gpu]\nhost = "my-gpu-box"\nworkspace = "/abs/ws"\nstorage = "/abs/storage"\n')
    cmd = remote.build(config.load(), "gpu", ["assets", "add", "--hf", "org/Data", "--kind", "dataset"], detach=True)[-1]
    assert "vexp-assets-add" in cmd and "org/Data.log" not in cmd and "/logs/vexp-assets-add" in cmd
