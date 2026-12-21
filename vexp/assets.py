"""Shared assets: datasets and model weights downloaded once, at a pinned revision, kept as published
and shared by every project on a site (`vexp assets ...`).

Switched on per site with `shared = "/abs/path"` in `[sites.<name>]`. Registered assets are never changed by vexp:

    <shared>/ASSETS.json                 registry: one entry per asset (source, revision, path, checksums)
    <shared>/datasets/<name>/...         files exactly as published on the Hub
    <shared>/models/<name>/...
    <shared>/checksums/<kind>__<name>.sha256

`vexp assets add --hf <org>/<repo> --kind dataset|model` downloads every file of the repo at one commit
into `<shared>/.incoming/<kind>s/<name>` (resumable: partial files end in `.part`), checks each file
against the Hub's own record (LFS sha256, or the git blob id for small files), then renames the
directory into place (all or nothing), makes its files and directories read-only, writes a sha256
list and registers the entry. The workspace keeps no copy: the shared path is the only name of the
files. An existing name or path is never changed; a mismatch adds nothing (the download stays in
`.incoming` for a resumed attempt).

0.6.0 downloaded into the workspace's storage and hard-linked into the shared root; entries added
that way keep `origin` (the workspace copy) in the registry.

Extracted from binbench (minibench/assets.py `add_asset`, commit f5e377e) and made project-agnostic;
the registry layout is the same, so registries written by either stay readable. Standard library only:
the Hub API (https://huggingface.co/docs/hub/api, `/api/<type>s/<repo>/revision/<rev>?blobs=true`)
and `resolve/<rev>/<path>` downloads; `HF_ENDPOINT` selects a mirror. A token (env var, default
HF_TOKEN) is sent only to the Hub host, never on redirects, and never written anywhere.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__
from .config import ConfigError

KINDS = ("dataset", "model")
CHUNK = 8 << 20
REGISTRY = "ASSETS.json"


def endpoint() -> str:
    return os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")


def shared_root(ws) -> Path:
    raw = ws.site.extra.get("shared")
    if not raw:
        raise ConfigError(f"site {ws.site.name} has no shared asset root: add `shared = \"/abs/path\"` to "
                          f"[sites.{ws.site.name}] in vexp.toml")
    return Path(os.path.expanduser(raw))


# ------------------------------------------------------------------ http

class _NoAuthRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects (the Hub sends large files to a CDN) without carrying the token along."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlparse(newurl).hostname != urllib.parse.urlparse(req.full_url).hostname:
            new.remove_header("Authorization")
        return new


_OPENER = urllib.request.build_opener(_NoAuthRedirect)


def _headers(url: str, token: str | None, extra: dict | None = None) -> dict:
    h = {"User-Agent": f"vexp/{__version__}", **(extra or {})}
    if token and urllib.parse.urlparse(url).hostname == urllib.parse.urlparse(endpoint()).hostname:
        h["Authorization"] = f"Bearer {token}"
    return h


def _open(url: str, headers: dict, timeout: int = 120):
    """One request (tests replace this)."""
    return _OPENER.open(urllib.request.Request(url, headers=headers), timeout=timeout)


def _retry(fn, tries: int = 8):
    for attempt in range(tries):
        try:
            return fn()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                raise ConfigError(f"Hugging Face refused the request (HTTP {e.code}): private or gated repo "
                                  "(set a token in HF_TOKEN or --token-env), or a wrong repo / revision") from None
            if attempt == tries - 1:
                raise ConfigError(f"Hugging Face request failed (HTTP {e.code})") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            if attempt == tries - 1:
                raise ConfigError(f"download failed after {tries} tries: {e}") from None
        time.sleep(min(60.0, 2.0 * 2 ** attempt))


def repo_files(repo: str, kind: str, revision: str | None, token: str | None) -> tuple[str, list[dict]]:
    """(commit sha, [{path, size, sha256 | None, blob}]) of `repo` at `revision` (default: main)."""
    rev = urllib.parse.quote(revision or "main", safe="")
    url = f"{endpoint()}/api/{kind}s/{repo}/revision/{rev}?blobs=true"
    info = _retry(lambda: json.loads(_open(url, _headers(url, token)).read()))
    files = [{"path": s["rfilename"], "size": (s.get("lfs") or {}).get("size", s.get("size")),
              "sha256": (s.get("lfs") or {}).get("sha256"), "blob": s.get("blobId")}
             for s in info.get("siblings", [])]
    if not info.get("sha") or not files:
        raise ConfigError(f"{repo}@{revision or 'main'}: the Hub returned no commit or no files")
    return info["sha"], files


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def _git_blob(p: Path) -> str:
    h = hashlib.sha1(f"blob {p.stat().st_size}\0".encode())
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def verify_file(p: Path, f: dict) -> tuple[bool, str]:
    """(ok, sha256) against the Hub's record: LFS sha256, else the git blob id, else the size."""
    if f.get("size") is not None and p.stat().st_size != f["size"]:
        return False, ""
    digest = _sha256(p)
    if f.get("sha256"):
        return digest == f["sha256"], digest
    if f.get("blob"):
        return _git_blob(p) == f["blob"], digest
    return True, digest


def _safe(rel: str) -> Path:
    q = Path(rel)
    if q.is_absolute() or ".." in q.parts:
        raise ConfigError(f"unsafe path in repo listing: {rel!r}")
    return q


def download_file(repo: str, kind: str, sha: str, f: dict, dest: Path, token: str | None) -> Path:
    """Download one file to `dest` (resume from `dest.part`); skip it if `dest` already matches."""
    if dest.exists() and verify_file(dest, f)[0]:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    prefix = "" if kind == "model" else f"{kind}s/"
    url = f"{endpoint()}/{prefix}{repo}/resolve/{sha}/{urllib.parse.quote(f['path'])}"

    def once():
        have = part.stat().st_size if part.exists() else 0
        if f.get("size") is not None and have >= f["size"]:
            return
        extra = {"Range": f"bytes={have}-"} if have else {}
        with _open(url, _headers(url, token, extra)) as r:
            if have and getattr(r, "status", 206) != 206:
                have = 0  # server ignored the range: start over
            with open(part, "ab" if have else "wb") as out:
                shutil.copyfileobj(r, out, CHUNK)
        if f.get("size") is not None and part.stat().st_size < f["size"]:
            raise ConnectionError(f"{f['path']}: short read")

    _retry(once)
    ok, _ = verify_file(part, f)
    if not ok:
        part.unlink()
        raise ConfigError(f"{f['path']}: downloaded file does not match the Hub's checksum (removed; run again)")
    part.replace(dest)
    return dest


# ------------------------------------------------------------------ registry

def load_registry(root: Path) -> dict:
    p = root / REGISTRY
    reg = json.loads(p.read_text()) if p.exists() else {}
    reg.setdefault("root", str(root))
    for k in KINDS:
        reg.setdefault(f"{k}s", {})
    return reg


def _write_registry(root: Path, reg: dict) -> None:
    p = root / REGISTRY
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(reg, indent=1, ensure_ascii=False) + "\n")
    tmp.replace(p)


INCOMING = ".incoming"


def _read_only(top: Path) -> None:
    """Drop write permission on every file and directory under `top` (deepest first)."""
    for f in top.rglob("*"):
        if f.is_file() and not f.is_symlink():
            f.chmod(f.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    for d in sorted([top, *[p for p in top.rglob("*") if p.is_dir()]], key=lambda p: -len(p.parts)):
        d.chmod(d.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def default_name(repo: str, sha: str) -> str:
    return f"{repo.split('/')[-1]}@{sha[:8]}"


def add(ws, repo: str, kind: str, revision: str | None = None, name: str | None = None,
        used_by: list[str] | None = None, token_env: str = "HF_TOKEN", jobs: int = 4,
        dry_run: bool = False, log=print) -> dict:
    if kind not in KINDS:
        raise ConfigError(f"--kind must be one of {', '.join(KINDS)}")
    if repo.count("/") != 1:
        raise ConfigError(f"--hf must look like <org>/<repo>, got {repo!r}")
    root = shared_root(ws)
    token = os.environ.get(token_env) or None
    sha, files = repo_files(repo, kind, revision, token)
    name = name or default_name(repo, sha)
    if "/" in name or name.startswith("."):
        raise ConfigError(f"bad asset name {name!r}")
    reg = load_registry(root)
    dst = root / f"{kind}s" / name
    total = sum(f.get("size") or 0 for f in files)
    if name in reg[f"{kind}s"] or dst.exists():
        e = reg[f"{kind}s"].get(name, {})
        if (e.get("revision") or e.get("hf_commit")) == sha:
            log(f"[vexp] {kind}s/{name}: already registered at {sha[:8]}, nothing to do")
            return {"name": name, "status": "exists", **e}
        raise ConfigError(f"{kind}s/{name} already exists in {root} (registered assets never change): pick another --name")
    src = root / INCOMING / f"{kind}s" / name
    log(f"[vexp] {kind}s/{name} <- {repo}@{sha}: {len(files)} files, {total / 1e9:.2f} GB"
        + (" (dry run)" if dry_run else f", downloading to {src}"))
    if dry_run:
        return {"name": name, "status": "dry run", "revision": sha, "files": len(files), "bytes": total}
    for f in files:
        _safe(f["path"])
    done = [0]

    def get(f):
        download_file(repo, kind, sha, f, src / f["path"], token)
        done[0] += 1
        log(f"[vexp]   {done[0]}/{len(files)} {f['path']}")
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
        list(ex.map(get, files))
    lines = []
    for f in files:
        ok, digest = verify_file(src / f["path"], f)
        if not ok:
            raise ConfigError(f"{f['path']}: does not match the Hub's checksum; nothing added")
        lines.append(f"{digest}  {f['path']}")
    # move into place: same filesystem, one rename (all or nothing); the shared path is the only name
    (root / "checksums").mkdir(parents=True, exist_ok=True)
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    _read_only(dst)
    ck = root / "checksums" / f"{kind}s__{name}.sha256"
    ck.write_text("\n".join(lines) + "\n")
    entry = {"source": repo, "revision": sha, "hf_commit": sha, "kind": kind, "path": str(dst),
             "origin": None, "used_by": used_by or [ws.name], "added_by": f"vexp {__version__} (vexp assets add)",
             "sha256": {"list": str(ck), "files": len(files), "bytes": total,
                        "hf_lfs_match": sum(1 for f in files if f.get("sha256")),
                        "hf_blob_match": sum(1 for f in files if not f.get("sha256") and f.get("blob")),
                        "hf_lfs_mismatch": 0, "no_reference": sum(1 for f in files if not f.get("sha256") and not f.get("blob")),
                        "checked": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}}
    reg = load_registry(root)  # re-read: another project may have added meanwhile
    reg[f"{kind}s"][name] = entry
    _write_registry(root, reg)
    log(f"[vexp] added {kind}s/{name}: {len(files)} files, {total / 1e9:.2f} GB, all match the Hub; "
        f"registered in {root / REGISTRY}")
    return {"name": name, "status": "added", **entry}


def check(ws, full: bool = False) -> list[tuple[str, str, str]]:
    """(verdict, asset, detail) per registered asset: the path is a real directory, the file list matches
    the sha256 list (and with `full`, every file's sha256)."""
    root = shared_root(ws)
    reg = load_registry(root)
    out = []
    for k in KINDS:
        for name, e in sorted(reg[f"{k}s"].items()):
            key = f"{k}s/{name}"
            p = Path(e.get("path", root / f"{k}s" / name))
            if p.is_symlink() or not p.is_dir():
                out.append(("FAIL", key, f"{p} is missing or not a real directory"))
                continue
            ckl = Path((e.get("sha256") or {}).get("list", root / "checksums" / f"{k}s__{name}.sha256"))
            if not ckl.exists():
                out.append(("WARN", key, "no sha256 list"))
                continue
            want = dict(reversed(ln.split("  ", 1)) for ln in ckl.read_text().splitlines() if "  " in ln)
            missing = [r for r in want if not (p / r).is_file()]
            if missing:
                out.append(("FAIL", key, f"{len(missing)} file(s) missing, e.g. {missing[0]}"))
                continue
            if full:
                bad = [r for r, d in want.items() if _sha256(p / r) != d]
                if bad:
                    out.append(("FAIL", key, f"{len(bad)} file(s) changed, e.g. {bad[0]}"))
                    continue
            out.append(("PASS", key, f"{len(want)} files{', sha256 ok' if full else ''}, rev {str(e.get('revision') or e.get('hf_commit') or '?')[:8]}"))
    return out
