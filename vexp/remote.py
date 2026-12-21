"""`vexp --on <site> <verb> ...`: run a verb in the workspace checkout on another site over ssh.

Deliberately narrow, so a person can pre-approve it for an agent:
- the host is the site's `host` (an ssh alias from your own ~/.ssh/config); nothing else is reachable;
- the command is always `cd <site workspace> && VEXP_SITE=<site> vexp <verb> <args>`, with every
  argument shell-quoted (`vexp` is the site's `vexp` path when set, else `vexp` on the host's PATH); only verbs in REMOTE_VERBS are allowed;
- no port / agent forwarding, no file copy. Results come back through the workspace's git (small
  files) or `vexp fetch` (copies run.json + predictions.jsonl of named runs with `ssh cat`).
- `--detach` starts the verb in a tmux session with a log under <storage>/logs/, for long runs;
  `vexp --on <site> wait <session>` blocks until it ends.
"""
from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

from .config import ConfigError, Site, Workspace

REMOTE_VERBS = {"run", "assets", "adopt", "freeze", "runs", "table", "index", "query", "cases", "compare", "check", "doctor", "budgets", "show",
                "list", "log", "wait", "prepare", "preview", "manual", "queue"}  # not confirm / gate: decisions are made locally
SSH_BASE = ["ssh", "-o", "BatchMode=yes", "-o", "ClearAllForwardings=yes"]


def _site(ws: Workspace, name: str) -> Site:
    sites = ws.sites()
    if name not in sites:
        raise ConfigError(f"site {name!r} is not defined in vexp.toml (have: {', '.join(sites)})")
    s = sites[name]
    if not s.host:
        raise ConfigError(f"site {name!r} has no host; run the command locally")
    return s


def build(ws: Workspace, site: str, argv: list[str], detach: bool = False, cli_cmd: str = "vexp") -> list[str]:
    if not argv or argv[0] not in REMOTE_VERBS:
        raise ConfigError(f"verb {argv[0] if argv else ''!r} cannot run remotely (allowed: {', '.join(sorted(REMOTE_VERBS))})")
    s = _site(ws, site)
    if s.vexp:  # the site's own vexp, e.g. in a venv that a non-interactive ssh PATH does not include
        cli_cmd = shlex.quote(s.vexp)
    inner = f"VEXP_SITE={shlex.quote(site)} {cli_cmd} " + " ".join(shlex.quote(a) for a in argv)
    if detach:
        sess = "vexp-" + "-".join(a for a in argv[:4] if not a.startswith("-"))[:40].replace(".", "_").replace(":", "_").replace("/", "_")
        log = f"{s.storage}/logs/{sess}.log"
        inner = (f"mkdir -p {shlex.quote(str(s.storage))}/logs && tmux new-session -d -s {shlex.quote(sess)} "
                 + shlex.quote(f"{inner} 2>&1 | tee -a {shlex.quote(log)}")
                 + f" && echo started tmux session {shlex.quote(sess)}, log {shlex.quote(log)}")
    cmd = f"cd {shlex.quote(str(s.workspace))} && {inner}"
    return [*SSH_BASE, s.host, cmd]


def wait_cmd(session: str) -> list[str]:
    return ["wait", session]


def execute(cmd: list[str]) -> int:
    return subprocess.call(cmd)


def fetch(ws: Workspace, site: str, run_ids: list[str]) -> list[Path]:
    """Copy run.json + predictions.jsonl of the named runs from a site into the local storage."""
    s = _site(ws, site)
    got = []
    for rid in run_ids:
        if "/" in rid or rid.startswith("."):
            raise ConfigError(f"bad run id {rid!r}")
        dst = ws.runs_dir / rid
        dst.mkdir(parents=True, exist_ok=True)
        for f in ("run.json", "predictions.jsonl"):
            src = f"{s.storage}/runs/{rid}/{f}"
            r = subprocess.run([*SSH_BASE, s.host, f"cat {shlex.quote(src)}"], capture_output=True)
            if r.returncode:
                raise ConfigError(f"fetch {rid}/{f} from {site}: {r.stderr.decode(errors='ignore').strip()}")
            (dst / f).write_bytes(r.stdout)
        got.append(dst)
    return got
