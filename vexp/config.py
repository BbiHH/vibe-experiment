"""Workspace configuration: the three locations and the sites they live on.

vexp separates three places and never assumes where any of them is:

  framework  this package (installed anywhere with pip)
  workspace  the user's project: vexp.toml, benches/, models/, manifests/, experiments/,
             RUNLOG.md, HANDOFF.md, AGENTS.md. Small text files, kept in the user's own git repo.
  storage    datasets, model weights, runs and logs. Large, not in git, often on a GPU server or
             a shared disk. Each site names its own storage path.

A *site* is one machine the workspace is checked out on (`[sites.<name>]` in vexp.toml). The
current site comes from $VEXP_SITE, else `defaults.site`. The workspace is found from
$VEXP_WORKSPACE, else by walking up from the current directory to the first vexp.toml.

`write_roots()` is the safety contract agents follow: vexp writes only inside the current
site's workspace and storage, and `vexp doctor` reports exactly those paths.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_NAME = "vexp.toml"
DEFAULT_BUDGETS = {"smoke": 4, "quick": 32, "standard": 64, "validation": 128}


class ConfigError(SystemExit):
    """A user-facing configuration problem (exits with the message, no traceback)."""


@dataclass
class Site:
    name: str
    workspace: Path
    storage: Path
    host: str | None = None  # ssh alias; None = this machine
    role: str = "dev"        # dev (tests and small checks only) | compute
    gpu_limit: int | None = None
    vexp: str | None = None  # the vexp command on that host, for `--on` (default: `vexp` on its PATH)
    extra: dict = field(default_factory=dict)


@dataclass
class Workspace:
    root: Path
    data: dict
    site: Site

    # ------------------------------------------------------------------ locations
    @property
    def name(self) -> str:
        return self.data.get("project", {}).get("name", self.root.name)

    @property
    def storage(self) -> Path:
        return self.site.storage

    def path(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)

    def storage_path(self, *parts: str) -> Path:
        return self.storage.joinpath(*parts)

    def resolve_data(self, p: str) -> Path:
        """Dataset paths in bench specs are relative to storage unless absolute."""
        q = Path(os.path.expanduser(p))
        return q if q.is_absolute() else self.storage / q

    @property
    def runs_dir(self) -> Path:
        return self.storage_path("runs")

    @property
    def manifests_dir(self) -> Path:
        return self.path("manifests")

    def write_roots(self) -> list[Path]:
        roots = [self.root.resolve(), self.storage.resolve()]
        if self.site.extra.get("shared"):  # add-only (`vexp assets add`)
            roots.append(Path(os.path.expanduser(self.site.extra["shared"])))
        return roots

    # ------------------------------------------------------------------ defaults
    @property
    def defaults(self) -> dict:
        return self.data.get("defaults", {})

    @property
    def budgets(self) -> dict[str, int]:
        raw = self.defaults.get("budgets", DEFAULT_BUDGETS)
        if isinstance(raw, (list, tuple)):  # size-named rungs (see ladder.py): [4, 64] -> n4, n64
            return {f"n{int(n)}": int(n) for n in sorted({int(x) for x in raw})}
        return dict(raw)

    @property
    def holdout(self) -> int:
        return int(self.defaults.get("holdout", 128))

    @property
    def seed(self) -> int:
        return int(self.defaults.get("seed", 0))

    @property
    def concurrency(self) -> int:
        return int(self.defaults.get("concurrency", 8))

    def sites(self) -> dict[str, Site]:
        return {n: _site(n, s, self.root) for n, s in self.data.get("sites", {}).items()}


def _expand(p: str, root: Path) -> Path:
    q = Path(os.path.expanduser(os.path.expandvars(p)))
    return q if q.is_absolute() else (root / q)


def _site(name: str, raw: dict, root: Path) -> Site:
    if "storage" not in raw:
        raise ConfigError(f"[sites.{name}] needs a `storage` path")
    known = {"workspace", "storage", "host", "role", "gpu_limit", "vexp"}
    host = raw.get("host")
    # A remote site's paths are paths on that host: keep them as written.
    ws = Path(raw["workspace"]) if host and "workspace" in raw else _expand(raw.get("workspace", "."), root)
    st = Path(raw["storage"]) if host else _expand(raw["storage"], root)
    return Site(name=name, workspace=ws, storage=st, host=host, role=raw.get("role", "compute" if host else "dev"),
                gpu_limit=raw.get("gpu_limit"), vexp=raw.get("vexp"), extra={k: v for k, v in raw.items() if k not in known})


def find_root(start: Path | None = None) -> Path:
    if start is not None and (Path(start) / CONFIG_NAME).exists():  # an explicit workspace wins
        return Path(start).resolve()
    env = os.environ.get("VEXP_WORKSPACE")
    if env:
        root = Path(env).expanduser()
        if not (root / CONFIG_NAME).exists():
            raise ConfigError(f"$VEXP_WORKSPACE={env} has no {CONFIG_NAME}")
        return root
    cur = (start or Path.cwd()).resolve()
    for d in [cur, *cur.parents]:
        if (d / CONFIG_NAME).exists():
            return d
    raise ConfigError(f"no {CONFIG_NAME} found from {cur} upwards; run `vexp init <dir>` or set $VEXP_WORKSPACE")


def load(start: Path | None = None, site: str | None = None) -> Workspace:
    root = find_root(start)
    try:
        data = tomllib.loads((root / CONFIG_NAME).read_text())
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{root / CONFIG_NAME}: {e}") from None
    sites = data.get("sites", {})
    if not sites:
        raise ConfigError(f"{root / CONFIG_NAME}: define at least one [sites.<name>]")
    name = site or os.environ.get("VEXP_SITE") or data.get("defaults", {}).get("site") or next(iter(sites))
    if name not in sites:
        raise ConfigError(f"site {name!r} is not defined in {CONFIG_NAME} (have: {', '.join(sites)})")
    s = _site(name, sites[name], root)
    if s.host is None:
        s.workspace = root  # the checkout we are standing in is this site's workspace
    return Workspace(root=root, data=data, site=s)
