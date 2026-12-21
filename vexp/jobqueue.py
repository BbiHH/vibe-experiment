"""Job queue: batch runs managed by a long-running daemon on a site, not by an agent.

A job is one (bench, protocol, model, split): the unit `vexp run` resolves to one run id. Agents and
the researcher add, inspect, skip, cancel, requeue and re-prioritise jobs; the daemon runs them.

Store (`<storage>/queue/`, on the site whose storage it is):
    state.json     jobs, flags (paused, stop) and the daemon's pid / host / heartbeat
    events.jsonl   append-only event log (one line per state change or control action)
    logs/<job>.log the job's `vexp run` output (appended on every attempt)
    daemon.log     the daemon's own output when started with `vexp queue start`
    .lock          every read-modify-write of state.json holds an exclusive `fcntl.flock` on it

States: queued -> running -> done | failed | cancelled;  queued -> skipped | cancelled;
running -> queued (daemon stopped with --now, or the daemon died); failed | cancelled | skipped |
done -> queued (`requeue`, which resumes the run: finished samples are kept).

The daemon runs each job as a child process `python -m vexp run -b B -p P -m M -s S` in the
workspace (same code path as `vexp run`: confirmation gate, reuse, per-sample retries, run lock,
checks), in its own process group, so cancelling one job signals only that child. Per-sample
predictions are appended as they finish, so a cancelled job keeps them and a later run resumes.
Exit code 0 or 1 (a check FAILed) is `done`; anything else is `failed`.

Concurrency: `[queue] max_jobs` (default 1) jobs at once. A job may declare `gpus` (default 0, for
jobs whose pre-job hook starts something on GPUs); the running jobs' `gpus` never exceed the site's
`gpu_limit`. The queue never signals a process it did not start.

Script jobs (`kind = "script"`, `vexp queue add --script PATH -- ARGS`): a git-tracked, unmodified
script of the workspace run as `PATH ARGS...` (no shell) in the workspace, with `CUDA_VISIBLE_DEVICES`
set to `gpus` idle GPU ids the daemon picks within `gpu_limit` (never GPUs a service or another job
holds). Exit 0 is `done`, anything else `failed`; the same retries, cancel, requeue, logs and events
as evaluation jobs. Each try (and `requeue`) runs the same command: the script resumes its own work.
The job records the script path, the workspace commit and the script's blob id at `add`; a script
changed since then is refused at launch.

Hook: `[queue] pre_job = ["name", ...]` calls functions registered with `@register_pre_job("name")`,
`fn(ws, job) -> None`, before each job; raising fails the job with the message. This is where a
workspace ensures its model endpoint is up when no serving backend runs it. Script jobs skip the hooks.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, checks, confirm, manifests, models, runner, serving
from .config import ConfigError, Workspace
from .io import append_jsonl, read_json, read_jsonl, write_json
from .registry import PRE_JOB, SERVING

STATES = ("queued", "running", "done", "failed", "skipped", "cancelled")
TERMINAL = ("done", "failed", "skipped", "cancelled")
JOB_RE = re.compile(r"j\d+")
KILL_GRACE_S = 10.0
HEARTBEAT_STALE_S = 120.0


# ------------------------------------------------------------------ store

def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _t(s: str | None) -> float | None:
    return dt.datetime.fromisoformat(s).timestamp() if s else None


class Store:
    """File-locked JSON state + append-only JSONL events under `<storage>/queue/`."""

    def __init__(self, ws: Workspace):
        self.ws = ws
        self.dir = ws.storage_path("queue")
        self.state_p = self.dir / "state.json"
        self.events_p = self.dir / "events.jsonl"
        self.logs = self.dir / "logs"

    @contextlib.contextmanager
    def edit(self):
        """Exclusive read-modify-write of state.json."""
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / ".lock", "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            try:
                st = self._read()
                yield st
                tmp = self.state_p.with_suffix(".tmp")
                write_json(tmp, st)
                os.replace(tmp, self.state_p)
            finally:
                fcntl.flock(lk, fcntl.LOCK_UN)

    def read(self) -> dict:
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / ".lock", "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_SH)
            try:
                return self._read()
            finally:
                fcntl.flock(lk, fcntl.LOCK_UN)

    def _read(self) -> dict:
        st = read_json(self.state_p) if self.state_p.exists() else {}
        st.setdefault("next_id", 1)
        st.setdefault("paused", False)
        st.setdefault("stop", None)
        st.setdefault("daemon", None)
        st.setdefault("logged_upto", 0)
        st.setdefault("jobs", {})
        st.setdefault("services", {})
        st.setdefault("paused_reason", None)
        st.setdefault("breaker", {"signature": None, "count": 0})
        return st

    def event(self, event: str, job: str | None = None, **kw) -> None:
        append_jsonl(self.events_p, {"t": now(), "event": event, **({"job": job} if job else {}), **kw})

    def events(self) -> list[dict]:
        return read_jsonl(self.events_p, tolerate_truncated_tail=True) if self.events_p.exists() else []

    def log_path(self, jid: str) -> Path:
        return self.logs / f"{jid}.log"


def job_of(st: dict, ref: str) -> dict:
    ref = ref.strip()
    if ref.isdigit():
        ref = f"j{int(ref)}"
    if ref not in st["jobs"]:
        raise ConfigError(f"no job {ref!r} in the queue (`vexp queue ls` lists them)")
    return st["jobs"][ref]


def _ordered(st: dict) -> list[dict]:
    return sorted(st["jobs"].values(), key=lambda j: j["seq"])


def is_script(j: dict) -> bool:
    return j.get("kind") == "script"


def _key(j: dict) -> tuple:
    if is_script(j):
        return "script", j["script"], tuple(j["args"])
    return j["bench"], j["protocol"], j["model"], j["split"]


def label(j: dict) -> str:
    """What a job runs, in one line: its run id, or the script command."""
    if is_script(j):
        return f"script {shlex.join([j['script'], *j['args']])} @ {(j.get('commit') or '?')[:10]}"
    return j["run_id"]


def queue_settings(ws: Workspace) -> dict:
    q = ws.data.get("queue", {})
    hooks = q.get("pre_job", [])
    pgc = q.get("per_gpu_concurrency")
    return {"max_jobs": max(1, int(q.get("max_jobs", 1))), "poll_s": float(q.get("poll_s", 2.0)),
            "pre_job": [hooks] if isinstance(hooks, str) else list(hooks), "serving": q.get("serving"),
            "per_gpu_concurrency": int(pgc) if pgc else None,
            "serve_timeout_s": float(q.get("serve_timeout_s", 1800)),
            "max_attempts": max(1, int(q.get("max_attempts", 3))),
            "retry_delay_s": float(q.get("retry_delay_s", 60)),
            "breaker_failures": int(q.get("breaker_failures", 3))}


def signature(error: str) -> str:
    """What makes two failures 'the same': the error's first line, numbers and paths blurred."""
    first = (error or "").strip().splitlines()[0] if (error or "").strip() else ""
    first = re.sub(r"(/[^\s:'\"]+)+", "<path>", first)
    return re.sub(r"\d+", "#", first)[:200]


def eligible(j: dict, t: float | None = None) -> bool:
    """A queued job whose retry delay (if any) is over."""
    return j["state"] == "queued" and (_t(j.get("retry_after")) or 0) <= (time.time() if t is None else t)


def _order(j: dict) -> tuple:
    """Queue order: fresh jobs by priority then FIFO; retried jobs after every fresh one."""
    return bool(j.get("retry")), -j["priority"], j["seq"]


# ------------------------------------------------------------------ add / control

def add(ws: Workspace, combos: list[tuple[str, str, str, str]], priority: int = 0, concurrency: int | None = None,
        gpus: int = 0, note: str | None = None) -> list[tuple[str, str]]:
    """Enqueue one job per combination; same gate as `vexp run`. Returns [(job id or '-', message)]."""
    limit = ws.site.gpu_limit
    if gpus < 0 or (limit is not None and gpus > limit):
        raise ConfigError(f"--gpus {gpus}: site {ws.site.name} allows at most {limit} GPU(s) (gpu_limit)")
    resolved = []
    for b, p, m, s in combos:  # check every combination before adding any, like `vexp run`
        rid, _, mspec, p = runner.run_id_for(ws, b, m, s, p)
        serving.group_of(mspec)  # a [serve] table must be complete before its jobs are queued
        confirm.require(ws, b, p, m, s)
        confirm.require_phase(ws, s, b)
        resolved.append((b, p, m, s, rid, len(manifests.load(ws, b, s))))
    out = []
    store = Store(ws)
    with store.edit() as st:
        active = {_key(j): j["id"] for j in st["jobs"].values() if j["state"] in ("queued", "running")}
        for b, p, m, s, rid, n in resolved:
            if (b, p, m, s) in active:
                out.append(("-", f"already in the queue as {active[(b, p, m, s)]}: {rid}"))
                continue
            jid = f"j{st['next_id']}"
            st["next_id"] += 1
            st["jobs"][jid] = {"id": jid, "seq": int(jid[1:]), "bench": b, "protocol": p, "model": m, "split": s,
                               "run_id": rid, "n_total": n, "priority": priority, "concurrency": concurrency,
                               "gpus": gpus, "state": "queued", "added": now(), "attempts": 0,
                               **({"note": note} if note else {})}
            active[(b, p, m, s)] = jid
            store.event("added", jid, run_id=rid, priority=priority)
            out.append((jid, rid))
    return out


def _git(ws: Workspace, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "-C", str(ws.root), *args], capture_output=True, text=True)
    except FileNotFoundError:
        raise ConfigError("git is not installed: script jobs run only git-tracked scripts") from None


def script_check(ws: Workspace, script: str) -> dict:
    """A script job's script: inside the workspace, tracked by git, unmodified. -> {script, commit, blob, argv0}"""
    root = ws.root.resolve()
    p = (root / os.path.expanduser(script)).resolve()
    try:
        rel = p.relative_to(root).as_posix()
    except ValueError:
        raise ConfigError(f"--script {script}: not inside the workspace {root}") from None
    if not p.is_file():
        raise ConfigError(f"--script {script}: no such file in the workspace")
    if _git(ws, "ls-files", "--error-unmatch", "--", rel).returncode:
        raise ConfigError(f"--script {rel} is not tracked by git: commit it first (a queued script must be "
                          "reproducible from the workspace's history)")
    dirty = _git(ws, "status", "--porcelain", "--", rel).stdout.strip()
    if dirty:
        raise ConfigError(f"--script {rel} has uncommitted changes ({dirty.split()[0]}): commit them first")
    commit = _git(ws, "rev-parse", "HEAD").stdout.strip()
    blob = _git(ws, "rev-parse", f"HEAD:./{rel}").stdout.strip()
    if os.access(p, os.X_OK):
        argv0 = [str(p)]
    elif p.suffix == ".sh":
        argv0 = ["bash", str(p)]
    elif p.suffix == ".py":
        argv0 = [sys.executable, str(p)]
    else:
        raise ConfigError(f"--script {rel}: not executable and not .sh / .py: `chmod +x` it (with a #! line) "
                          "and commit that")
    return {"script": rel, "commit": commit, "blob": blob, "argv0": argv0}


def check_args(args: list[str]) -> list[str]:
    """Script arguments go to the process as they are (never through a shell); one line each."""
    out = []
    for a in args:
        if not isinstance(a, str) or any(c in a for c in "\0\n\r"):
            raise ConfigError(f"script argument {a!r}: arguments must be single-line strings")
        out.append(a)
    return out


def add_script(ws: Workspace, script: str, args: list[str], priority: int = 0, gpus: int = 0,
               note: str | None = None) -> tuple[str, str]:
    """Enqueue one script job. Returns (job id or '-', message)."""
    limit = ws.site.gpu_limit
    if gpus < 0 or (limit is not None and gpus > limit):
        raise ConfigError(f"--gpus {gpus}: site {ws.site.name} allows at most {limit} GPU(s) (gpu_limit)")
    info = script_check(ws, script)
    args = check_args(list(args))
    store = Store(ws)
    with store.edit() as st:
        key = ("script", info["script"], tuple(args))
        same = [j["id"] for j in st["jobs"].values() if j["state"] in ("queued", "running") and _key(j) == key]
        if same:
            return "-", f"already in the queue as {same[0]}: {shlex.join([info['script'], *args])}"
        jid = f"j{st['next_id']}"
        st["next_id"] += 1
        j = {"id": jid, "seq": int(jid[1:]), "kind": "script", "script": info["script"], "args": args,
             "commit": info["commit"], "blob": info["blob"], "run_id": None, "n_total": 0, "priority": priority,
             "gpus": gpus, "state": "queued", "added": now(), "attempts": 0, **({"note": note} if note else {})}
        st["jobs"][jid] = j
        store.event("added", jid, kind="script", script=info["script"], args=args, commit=info["commit"],
                    blob=info["blob"], gpus=gpus, priority=priority)
    return jid, label(j)


def skip(ws: Workspace, ref: str, note: str | None = None) -> str:
    store = Store(ws)
    with store.edit() as st:
        j = job_of(st, ref)
        if j["state"] != "queued":
            raise ConfigError(f"{j['id']} is {j['state']}: only a queued job can be skipped"
                              + (" (use `vexp queue cancel` for a running one)" if j["state"] == "running" else ""))
        j.update(state="skipped", finished=now(), **({"note": note} if note else {}))
        store.event("skipped", j["id"], **({"note": note} if note else {}))
    return f"{j['id']} skipped; nothing else in the queue changed"


def cancel(ws: Workspace, ref: str, note: str | None = None) -> str:
    store = Store(ws)
    with store.edit() as st:
        j = job_of(st, ref)
        if j["state"] == "queued":
            j.update(state="cancelled", finished=now(), **({"note": note} if note else {}))
            store.event("cancelled", j["id"], **({"note": note} if note else {}))
            return f"{j['id']} cancelled before it started"
        if j["state"] != "running":
            raise ConfigError(f"{j['id']} is {j['state']}: nothing to cancel")
        j["cancel_requested"] = True
        if note:
            j["note"] = note
        store.event("cancel_requested", j["id"], **({"note": note} if note else {}))
    alive = daemon_status(st)["alive"]
    kept = ("the script's process group gets SIGTERM, SIGKILL after "
            f"{int(KILL_GRACE_S)}s" if is_script(j) else "finished samples are kept")
    return (f"{j['id']} cancel requested; the daemon stops only this job within a few seconds, {kept} "
            f"(`vexp queue requeue {j['id']}` runs it again)"
            + ("" if alive else ". WARN: no live daemon: the request waits until one runs"))


def requeue(ws: Workspace, ref: str) -> str:
    store = Store(ws)
    with store.edit() as st:
        j = job_of(st, ref)
        if j["state"] in ("queued", "running"):
            raise ConfigError(f"{j['id']} is already {j['state']}")
        clash = [o["id"] for o in st["jobs"].values() if o["id"] != j["id"] and _key(o) == _key(j)
                 and o["state"] in ("queued", "running")]
        if clash:
            raise ConfigError(f"the same run is already {clash[0]} in the queue")
        for k in ("finished", "cancel_requested", "error", "pid", "host", "result", "retry", "retry_after", "devices"):
            j.pop(k, None)
        j.update(state="queued", tries=0)  # a manual requeue gets max_attempts fresh tries
        store.event("requeued", j["id"])
    if is_script(j):
        return f"{j['id']} queued again; it re-runs {label(j)} (the script resumes its own work)"
    return f"{j['id']} queued again; it resumes {j['run_id']} (finished samples are kept)"


def edit_priority(ws: Workspace, ref: str, priority: int) -> str:
    store = Store(ws)
    with store.edit() as st:
        j = job_of(st, ref)
        old = j["priority"]
        j["priority"] = priority
        store.event("priority", j["id"], old=old, new=priority)
    return f"{j['id']} priority {old} -> {priority}" + ("" if j["state"] == "queued" else f" (it is {j['state']})")


def set_flag(ws: Workspace, flag: str, value) -> None:
    store = Store(ws)
    with store.edit() as st:
        st[flag] = value
        if flag == "paused":  # pause / resume by hand: the breaker's reason and count start over
            st["paused_reason"] = None
            st["breaker"] = {"signature": None, "count": 0}
        store.event({"paused": "paused" if value else "resumed", "stop": f"stop_{value}"}[flag],
                    **({"reason": "by hand"} if flag == "paused" and value else {}))


# ------------------------------------------------------------------ inspection

def _alive(pid) -> bool:
    return isinstance(pid, int) and runner._alive(pid)


def daemon_status(st: dict) -> dict:
    d = st.get("daemon")
    if not d:
        return {"alive": False, "text": "not running"}
    if d.get("host") == socket.gethostname():
        alive = _alive(d.get("pid"))
    else:  # another host shares this storage: trust a recent heartbeat
        alive = (time.time() - (_t(d.get("heartbeat")) or 0)) < HEARTBEAT_STALE_S
    if not alive:
        return {"alive": False, "text": f"not running (last pid {d.get('pid')} on {d.get('host')}, "
                                        f"heartbeat {d.get('heartbeat')})"}
    flags = (", paused" if st.get("paused") else "") + (f", stopping ({st['stop']})" if st.get("stop") else "")
    return {"alive": True, "text": f"running (pid {d['pid']} on {d['host']} since {d['started']}{flags})"}


def done_count(ws: Workspace, run_id: str | None) -> int:
    if not run_id:
        return 0
    p = ws.runs_dir / run_id / "predictions.jsonl"
    if not p.exists():
        return 0
    last = {}
    for r in read_jsonl(p, tolerate_truncated_tail=True):
        last[r.get("sample_id")] = r.get("status")
    return sum(v == "ok" for v in last.values())


def _dur(s: float | None) -> str:
    if s is None:
        return "-"
    s = int(s)
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


def progress(ws: Workspace, j: dict) -> dict:
    done = done_count(ws, j.get("run_id"))
    n = j.get("n_total") or 0
    start, end = _t(j.get("started")), _t(j.get("finished"))
    elapsed = ((end or time.time()) - start) if start and j["state"] != "queued" else None
    eta = None
    if j["state"] == "running" and elapsed:
        rate = (done - j.get("done_at_start", 0)) / elapsed
        eta = (n - done) / rate if rate > 0 else None
    res = j.get("result") or {}
    errors = res.get("n_error")
    if errors is None and j.get("run_id") and (ws.runs_dir / j["run_id"] / "predictions.jsonl").exists():
        p = ws.runs_dir / j["run_id"] / "predictions.jsonl"
        last = {r.get("sample_id"): r.get("status") for r in read_jsonl(p, tolerate_truncated_tail=True)}
        errors = sum(v == "error" for v in last.values())
    return {"done": done, "n": n, "elapsed": elapsed, "eta": eta, "errors": errors or 0}


def ls(ws: Workspace, show_all: bool = False) -> str:
    st = Store(ws).read()
    jobs = _ordered(st)
    counts = {s: sum(j["state"] == s for j in jobs) for s in STATES}
    paused = "" if not st.get("paused") else (f"  [queue PAUSED: {st['paused_reason']}; `vexp queue resume` after fixing it]"
                                              if st.get("paused_reason") else "  [queue PAUSED]")
    lines = [f"daemon: {daemon_status(st)['text']}" + paused,
             "jobs: " + ", ".join(f"{counts[s]} {s}" for s in STATES if counts[s]) if jobs else "jobs: none"]
    svcs = st.get("services") or {}
    if svcs:
        lines += ["", "| service | model | GPUs | state | running jobs | in-flight budget |", "|---|---|---|---|---|---|"]
        for k, v in svcs.items():
            nrun = sum(j["state"] == "running" and j.get("service") == k for j in jobs)
            state = v["state"] + (f" ({v['reason']})" if v.get("reason") else "")
            lines.append(f"| {k} | {v['model']} | {','.join(map(str, v['gpus']))} | {state} | {nrun} | "
                         f"{v.get('slots') or '-'} |")
    if not show_all:
        recent = [j for j in jobs if j["state"] not in TERMINAL][:] + [j for j in jobs if j["state"] in TERMINAL][-10:]
        jobs = sorted(recent, key=lambda j: j["seq"])
    if not jobs:
        return "\n".join(lines)
    order = {j["id"]: i + 1 for i, j in enumerate(sorted((j for j in jobs if j["state"] == "queued"),
                                                         key=_order))}
    lines += ["", "| job | state | prio | next | bench / protocol / model / split | progress | errors | elapsed | ETA | result |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for j in jobs:
        pr = progress(ws, j)
        res = j.get("result") or {}
        acc = res.get("accuracy")
        result = (f"acc {acc:.3f}" if isinstance(acc, (int, float)) else "") + (f" checks {res['checks']}" if res.get("checks") else "")
        if j["state"] == "failed":
            result = (j.get("error") or "")[:60]
        elif j["state"] == "queued" and j.get("retry"):
            wait = (_t(j.get("retry_after")) or 0) - time.time()
            result = f"retry {j.get('tries', 0) + 1}" + (f" in {_dur(wait)}" if wait > 0 else "") + \
                     f": {(j.get('error') or '')[:45]}"
        elif j["state"] in ("skipped", "cancelled") and j.get("note"):
            result = j["note"][:60]
        state = j["state"] + (" (cancelling)" if j.get("cancel_requested") and j["state"] == "running" else "")
        if is_script(j):
            what = "script " + shlex.join([j["script"], *j["args"]])
            what = (what[:57] + "...") if len(what) > 60 else what
            if j.get("devices") is not None and j["state"] == "running":
                what += f" (GPUs {','.join(map(str, j['devices'])) or 'none'})"
            if j["state"] == "done":
                result = "exit 0"
            lines.append(f"| {j['id']} | {state} | {j['priority']} | {order.get(j['id'], '')} | {what} | - | - | "
                         f"{_dur(pr['elapsed'])} | - | {result.strip()} |")
            continue
        lines.append(f"| {j['id']} | {state} | {j['priority']} | {order.get(j['id'], '')} | "
                     f"{j['bench']} / {j['protocol']} / {j['model']} / {j['split']} | {pr['done']}/{pr['n']} | "
                     f"{pr['errors']} | {_dur(pr['elapsed'])} | {_dur(pr['eta'])} | {result.strip()} |")
    if not show_all and len(jobs) < len(st["jobs"]):
        lines.append(f"\n({len(st['jobs']) - len(jobs)} older finished job(s) hidden; --all shows them)")
    return "\n".join(lines)


def tail(p: Path, n: int) -> list[str]:
    if not p.exists():
        return []
    with open(p, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 64 * 1024))
        return f.read().decode("utf-8", errors="replace").splitlines()[-n:]


def show(ws: Workspace, ref: str, lines: int = 20) -> str:
    store = Store(ws)
    st = store.read()
    j = job_of(st, ref)
    pr = progress(ws, j)
    head = [f"{j['id']}  {j['state']}" + ("  (cancel requested)" if j.get("cancel_requested") else "")]
    if is_script(j):
        head += [f"  script    {j['script']}  (commit {j.get('commit')}, blob {(j.get('blob') or '?')[:12]})",
                 f"  args      {shlex.join(j['args']) or '(none)'}",
                 f"  priority  {j['priority']}   gpus {j.get('gpus', 0)}"
                 + (f"   CUDA_VISIBLE_DEVICES {','.join(map(str, j['devices']))}" if j.get("devices") else ""),
                 f"  elapsed   {_dur(pr['elapsed'])}"]
    else:
        head += [f"  run       {j['run_id']}",
                 f"  combo     bench {j['bench']}, protocol {j['protocol']}, model {j['model']}, split {j['split']}",
                 f"  priority  {j['priority']}   gpus {j.get('gpus', 0)}   concurrency {j.get('concurrency') or 'default'}",
                 f"  progress  {pr['done']}/{pr['n']} samples, {pr['errors']} error(s), elapsed {_dur(pr['elapsed'])}, ETA {_dur(pr['eta'])}"]
    out = head + [
           f"  times     added {j.get('added')}  started {j.get('started', '-')}  finished {j.get('finished', '-')}",
           f"  attempts  {j.get('attempts', 0)} started, {j.get('tries', 0)} tried since added / requeued"
           + (f", next try after {j['retry_after']}" if j.get("retry") and j["state"] == "queued" else "")
           + (f"   pid {j['pid']} on {j.get('host')}" if j.get("pid") else "")]
    if j.get("service"):
        sv = (st.get("services") or {}).get(j["service"])
        out.append(f"  service   {j['service']}" + (f" ({sv['state']}, GPUs {sv['gpus']}, in-flight budget "
                                                    f"{sv.get('slots') or '-'})" if sv else " (stopped)"))
    if j.get("note"):
        out.append(f"  note      {j['note']}")
    if j.get("error"):
        out.append(f"  error     {j['error']}")
    if j.get("result"):
        out.append(f"  result    {json.dumps(j['result'], ensure_ascii=False)}")
    evs = [e for e in store.events() if e.get("job") == j["id"]]
    out.append("  events    " + "; ".join(f"{e['t'][11:19]} {e['event']}" for e in evs[-8:]))
    lg = store.log_path(j["id"])
    out += ["", f"--- last {lines} lines of {lg} ---", *tail(lg, lines)]
    return "\n".join(out)


def runlog_entry(ws: Workspace, title: str | None, who: str, commit: str, append: bool) -> str:
    """Draft a RUNLOG.md entry from queue events since the last `queue log --append`."""
    store = Store(ws)
    st = store.read()
    evs = store.events()
    new = evs[st.get("logged_upto", 0):]
    finished = []
    for e in new:
        if e.get("event") in TERMINAL and e.get("job") in st["jobs"] and e["job"] not in finished:
            finished.append(e["job"])
    lines = [f"## {dt.date.today().isoformat()} — {title or 'queue'} (by {who})", "",
             f"- site: {ws.site.name}; workspace commit: {commit}; vexp {__version__}; "
             f"{len(new)} queue event(s) since the last entry"]
    if not finished:
        lines.append("- no job finished since the last entry")
    for jid in finished:
        j = st["jobs"][jid]
        pr = progress(ws, j)
        res = j.get("result") or {}
        base = f"- {jid} {j['state']} `{label(j)}`"
        if is_script(j):
            lines.append(base + (f": {(j.get('error') or '')[:200]}" if j["state"] == "failed" else
                                 f" ({_dur(pr['elapsed'])})" + (f": {j['note']}" if j.get("note") else "")))
        elif j["state"] == "done":
            acc = res.get("accuracy")
            lines.append(f"{base}: acc {('%.3f' % acc) if isinstance(acc, (int, float)) else 'n/a'} "
                         f"({res.get('n_scored', '?')}/{res.get('n_total', '?')}), errors {res.get('n_error', 0)}, "
                         f"checks {res.get('checks', '?')}, {_dur(pr['elapsed'])}")
        elif j["state"] == "failed":
            lines.append(f"{base}: {(j.get('error') or '')[:200]}")
        else:
            lines.append(f"{base} at {pr['done']}/{pr['n']} samples" + (f": {j['note']}" if j.get("note") else ""))
    lines += ["- command: `vexp queue add ...` (daemon)", "- surprising: ", "- uncertain: ", ""]
    text = "\n".join(lines)
    if append:
        with open(ws.path("RUNLOG.md"), "a") as fh:
            fh.write("\n" + text)
        with store.edit() as st2:
            st2["logged_upto"] = len(evs)
    return text


# ------------------------------------------------------------------ daemon

def start_detached(ws: Workspace) -> str:
    """Start `vexp queue daemon` in a tmux session on this machine, with its log in the queue dir."""
    st = Store(ws).read()
    ds = daemon_status(st)
    if ds["alive"]:
        raise ConfigError(f"a queue daemon is already {ds['text']}")
    sess = "vexp-queue-" + re.sub(r"[^A-Za-z0-9_-]", "_", ws.name)[:40]
    Store(ws).dir.mkdir(parents=True, exist_ok=True)
    log = Store(ws).dir / "daemon.log"
    env = f"VEXP_SITE={shlex.quote(ws.site.name)} VEXP_WORKSPACE={shlex.quote(str(ws.root))}"
    inner = (f"cd {shlex.quote(str(ws.root))} && {env} {shlex.quote(sys.executable)} -m vexp queue daemon "
             f"2>&1 | tee -a {shlex.quote(str(log))}")
    try:
        r = subprocess.run(["tmux", "new-session", "-d", "-s", sess, inner], capture_output=True, text=True)
    except FileNotFoundError:
        raise ConfigError("tmux is not installed on this site; run `vexp queue daemon` under your own supervisor") from None
    if r.returncode:
        raise ConfigError(f"tmux: {r.stderr.strip()}")
    return f"started queue daemon in tmux session {sess}, log {log}"


class Daemon:
    def __init__(self, ws: Workspace, poll: float | None = None, log=print):
        self.ws = ws
        self.store = Store(ws)
        self.cfg = queue_settings(ws)
        self.poll = self.cfg["poll_s"] if poll is None else poll
        self.log = log
        self.children: dict[str, tuple[subprocess.Popen, object]] = {}
        self.host = socket.gethostname()
        self.pid = os.getpid()
        self.signalled = False
        self.services: dict[str, dict] = {}  # serving groups this daemon started (mirrored to state.json)
        self.backend = None
        self._gcache: dict[str, dict | None] = {}
        self._warned: set = set()
        if self.cfg["serving"]:
            name = self.cfg["serving"]
            if name not in SERVING:
                raise ConfigError(f"[queue] serving = {name!r} is not registered (add a @register_serving plugin; "
                                  f"have: {', '.join(sorted(SERVING)) or 'none'})")
            self.backend = SERVING[name](ws)

    # -- helpers
    def _emit(self, msg: str) -> None:
        self.log(f"[vexp queue {now()}] {msg}")

    def _claim(self) -> None:
        with self.store.edit() as st:
            ds = daemon_status(st)
            if ds["alive"] and st["daemon"].get("pid") != self.pid:
                raise ConfigError(f"a queue daemon is already {ds['text']}")
            st["daemon"] = {"pid": self.pid, "host": self.host, "started": now(), "heartbeat": now(),
                            "vexp": __version__}
            st["stop"] = None  # a stale stop request from an earlier daemon does not stop this one
            for j in st["jobs"].values():  # jobs a dead daemon left running go back to the queue
                if j["state"] == "running":
                    j.pop("pid", None)
                    j.pop("devices", None)
                    if j.pop("cancel_requested", None):  # the cancel asked for while no daemon ran
                        j.update(state="cancelled", finished=now())
                        self.store.event("cancelled", j["id"], reason="cancel requested while the daemon was gone")
                    else:
                        j["state"] = "queued"
                        self.store.event("requeued", j["id"], reason="daemon was gone")
            leftover = st.get("services") or {}
            st["services"] = {}
            self.store.event("daemon_start", pid=self.pid, host=self.host)
        for k, v in leftover.items():  # services a dead daemon left: stop them, their GPUs are re-split
            if self.backend:
                with contextlib.suppress(Exception):
                    self.backend.down({**v["group"], "gpus": v["gpus"]})
            self.store.event("service_down", service=k, reason="left by an earlier daemon")
        self._emit(f"daemon started (pid {self.pid}, max_jobs {self.cfg['max_jobs']}, "
                   f"gpu_limit {self.ws.site.gpu_limit}, serving {self.cfg['serving'] or 'off'})")

    # -- serving groups
    def _group(self, j: dict) -> dict | None:
        """The job's serving group (None: no backend, or the model is not served by the queue)."""
        if not self.backend or is_script(j):
            return None
        if j["model"] not in self._gcache:
            try:
                self._gcache[j["model"]] = serving.group_of(models.load_spec(self.ws, j["model"]))
            except BaseException as e:  # a broken spec fails the job at launch, not the daemon
                if isinstance(e, KeyboardInterrupt):
                    raise
                self._gcache[j["model"]] = None
        return self._gcache[j["model"]]

    def _svc_group(self, svc: dict) -> dict:
        return {**svc["group"], "gpus": list(svc["gpus"])}

    def _down(self, key: str, reason: str) -> None:
        svc = self.services.pop(key)
        try:
            self.backend.down(self._svc_group(svc))
        except Exception as e:  # reported; the GPUs are only re-used once idle_gpus says they are free
            self._emit(f"service {key} down raised {type(e).__name__}: {e}")
        self.store.event("service_down", service=key, model=svc["model"], gpus=svc["gpus"], reason=reason)
        self._emit(f"service {key} ({svc['model']}) stopped: {reason}; GPUs {svc['gpus']} released")

    def _failed(self, st: dict, j: dict, error: str, **kw) -> None:
        """A failed try (under the state lock): back to the END of the queue after a growing delay while
        tries are left, else `failed`; then the circuit breaker."""
        error = error[:500]
        j.pop("pid", None)
        tries, cap = j.get("tries", 0), self.cfg["max_attempts"]
        if tries < cap:
            delay = self.cfg["retry_delay_s"] * 2 ** (tries - 1) if tries > 0 else 0
            j.update(state="queued", retry=True, error=error,
                     retry_after=dt.datetime.fromtimestamp(time.time() + delay, dt.timezone.utc).isoformat(timespec="seconds"))
            j.pop("finished", None)
            self.store.event("failed", j["id"], error=error, retry=True, tries=tries, max_attempts=cap, **kw)
            self._emit(f"{j['id']} failed (try {tries}/{cap}), retried after the other queued jobs in "
                       f"{_dur(delay)}: {error[:200]}")
        else:
            j.update(state="failed", finished=now(), error=error)
            self.store.event("failed", j["id"], error=error, tries=tries, max_attempts=cap, **kw)
            self._emit(f"{j['id']} failed (try {tries}/{cap}, no tries left): {error[:200]}")
        k = self.cfg["breaker_failures"]
        if k <= 0:
            return
        sig = signature(error)
        b = st["breaker"]
        b["count"] = b["count"] + 1 if b.get("signature") == sig else 1
        b["signature"] = sig
        if b["count"] >= k and not st.get("paused"):
            st["paused"] = True
            st["paused_reason"] = f"{b['count']} consecutive failures with the same error: {sig}"
            self.store.event("paused", reason=st["paused_reason"], breaker=True)
            self._emit(f"queue PAUSED by the circuit breaker: {st['paused_reason']}")

    def _succeeded(self, st: dict) -> None:
        st["breaker"] = {"signature": None, "count": 0}

    def _fail_group(self, key: str, error: str) -> None:
        with self.store.edit() as st:
            for j in sorted(st["jobs"].values(), key=lambda j: j["seq"]):
                if eligible(j) and (self._group(j) or {}).get("key") == key:
                    j["tries"] = j.get("tries", 0) + 1
                    self._failed(st, j, error)

    def _idle_gpus(self) -> list[int] | None:
        fn = getattr(self.backend, "idle_gpus", None) if self.backend else None
        return fn() if fn else serving.nvidia_idle_gpus()

    def _services(self, st: dict, starting_allowed: bool) -> None:
        """Start, poll, drain and stop services so each group with work has one, within gpu_limit."""
        active: dict[str, dict] = {}
        running_on: dict[str, int] = {}
        for j in st["jobs"].values():
            if j["state"] == "running" and j.get("service"):
                running_on[j["service"]] = running_on.get(j["service"], 0) + 1
            if j["state"] not in ("queued", "running"):  # paused: queued work still keeps its service up
                continue
            g = self._group(j) if j["state"] == "queued" else None
            key = g["key"] if g else j.get("service")
            if not key:
                continue
            a = active.setdefault(key, {"key": key, "priority": j["priority"], "seq": j["seq"], "group": g,
                                        "due": False})
            a["priority"], a["seq"] = max(a["priority"], j["priority"]), min(a["seq"], j["seq"])
            a["group"] = a["group"] or g
            a["due"] = a["due"] or j["state"] == "running" or eligible(j)  # a job waiting to retry starts nothing
        for key in list(self.services):  # no work left, or drained: stop it and free its GPUs
            svc = self.services[key]
            if running_on.get(key, 0) == 0 and (key not in active or svc["state"] == "draining"):
                self._down(key, "drained to re-split GPUs" if svc["state"] == "draining" and key in active
                           else "no queued or running job needs it")
        for key, svc in list(self.services.items()):  # starting services: ready yet?
            if svc["state"] != "starting":
                continue
            try:
                info = self.backend.ready(self._svc_group(svc))
            except Exception as e:
                info, err = None, f"{type(e).__name__}: {e}"
            else:
                err = None
            if info is not None:
                svc.update(state="ready", endpoint=dict(info), ready_at=now())
                self.store.event("service_ready", service=key, endpoint=svc["endpoint"])
                self._emit(f"service {key} ({svc['model']}) ready on GPUs {svc['gpus']}")
            elif err or time.time() - _t(svc["since"]) > self.cfg["serve_timeout_s"]:
                self._down(key, "failed to start")
                self._fail_group(key, f"service for {svc['model']} did not become ready"
                                      + (f": {err}" if err else f" within {int(self.cfg['serve_timeout_s'])}s"))
        if not starting_allowed:
            return
        todo = [a for a in active.values() if a["key"] not in self.services and a["group"] and a["due"]]
        draining = any(v["state"] == "draining" for v in self.services.values())
        if not todo and draining:
            return
        idle = self._idle_gpus()
        if idle is None:
            if todo and "idle" not in self._warned:
                self._warned.add("idle")
                self._emit("WARN cannot tell which GPUs are idle (no nvidia-smi and the backend has no idle_gpus): "
                           "no service is started")
            return
        for k, a in active.items():
            a["incumbent"] = k in self.services and self.services[k]["state"] != "draining"
        held = [g for v in self.services.values() for g in v["gpus"]]
        on_jobs = {int(g) for j in st["jobs"].values() if j["state"] == "running" for g in j.get("devices") or []}
        free = [g for g in idle if g not in held and int(g) not in on_jobs]
        job_gpus = sum(j.get("gpus", 0) for j in st["jobs"].values() if j["state"] == "running")
        t = time.time()
        waiting = [j for j in st["jobs"].values() if is_script(j) and j.get("gpus", 0) > 0 and eligible(j, t)]

        def reserve(prio):  # a new service leaves the GPUs of waiting script jobs of equal or higher priority
            return sum(j["gpus"] for j in waiting if j["priority"] >= prio)
        limit = self.ws.site.gpu_limit if self.ws.site.gpu_limit is not None else len(held) + len(free)
        room = limit - job_gpus - len(held)
        want = serving.targets(list(active.values()), min(limit - job_gpus, len(held) + len(free)))
        starving = None  # the highest priority among groups that should hold GPUs but got none
        for a in sorted(todo, key=lambda a: (-a["priority"], a["seq"])):
            r = reserve(a["priority"])
            n = min(want[a["key"]], len(free) - r, room - r)
            if n < 1:
                if want[a["key"]] > 0 and (starving is None or a["priority"] > starving):
                    starving = a["priority"]
                continue
            gpus, free, room = free[:n], free[n:], room - n
            g = a["group"]
            svc = {"key": a["key"], "model": g["model"], "group": g, "gpus": gpus, "state": "starting", "since": now()}
            if self.cfg["per_gpu_concurrency"]:
                svc["slots"] = self.cfg["per_gpu_concurrency"] * len(gpus)
                svc["slots_dir"] = str(self.store.dir / "inflight" / f"{a['key']}-{int(time.time() * 1000)}")
            try:
                self.backend.up(self._svc_group(svc), list(gpus))
            except Exception as e:
                free += gpus
                room += len(gpus)
                with contextlib.suppress(Exception):
                    self.backend.down(self._svc_group(svc))
                self._fail_group(a["key"], f"service for {g['model']} failed to start: {type(e).__name__}: {e}")
                continue
            self.services[a["key"]] = svc
            self.store.event("service_up", service=a["key"], model=g["model"], gpus=gpus)
            self._emit(f"service {a['key']} ({g['model']}) starting on GPUs {gpus}")
        if draining:
            return
        # one service gives GPUs back at a time: to a group with none (it drains, then restarts smaller),
        # or to itself when free GPUs would at least double it (it drains, then restarts bigger)
        live = [(k, v) for k, v in self.services.items() if v["state"] != "draining"]
        if starving is not None:
            # only a service holding more than its share drains, the lowest priority first; with more groups
            # than GPUs an incumbent keeps its GPUs unless a higher-priority group is waiting
            prio = lambda k: active[k]["priority"] if k in active else float("-inf")
            over = sorted((prio(k), -(len(v["gpus"]) - want.get(k, 0)), k) for k, v in live
                          if len(v["gpus"]) > want.get(k, 0) and (want.get(k, 0) > 0 or prio(k) < starving))
            if over:
                self._drain(over[0][2], "another group has no GPUs")
            return
        for k, v in live:
            deficit = want.get(k, 0) - len(v["gpus"])
            if v["state"] == "ready" and deficit >= len(v["gpus"]) and len(free) >= deficit and room >= deficit:
                self._drain(k, f"restarts on {want[k]} GPUs")
                return

    def _drain(self, key: str, reason: str) -> None:
        self.services[key].update(state="draining", reason=reason)
        self.store.event("service_draining", service=key, reason=reason)
        self._emit(f"service {key} draining: {reason}; its running jobs finish, new ones wait")

    def _publish_services(self) -> None:
        with self.store.edit() as st:
            st["services"] = {k: dict(v) for k, v in self.services.items()}

    def _kill(self, jid: str) -> None:
        proc, fh = self.children.pop(jid)
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)  # only the child's own process group
            try:
                proc.wait(KILL_GRACE_S)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        fh.close()

    def _wrote_result(self, j: dict) -> bool:
        """Did this attempt finish its run (run.json written after the job started)?"""
        if is_script(j):
            return False
        p = self.ws.runs_dir / j["run_id"] / "run.json"
        try:
            return (_t(read_json(p).get("finished")) or 0) >= (_t(j.get("started")) or 0)
        except (OSError, ValueError):
            return False

    def _result(self, j: dict, rc: int) -> dict:
        res = {"rc": rc}
        p = self.ws.runs_dir / j["run_id"] / "run.json"
        if p.exists():
            m = read_json(p).get("metrics", {})
            res.update({k: m.get(k) for k in ("accuracy", "n_scored", "n_total", "n_error")})
            try:
                res["checks"] = checks.worst(checks.check_run(self.ws, p.parent))
            except Exception as e:  # a check crashing is reported, never fatal to the daemon
                res["checks"] = f"error: {type(e).__name__}"
        return res

    # -- one pass
    def _reap(self) -> None:
        for jid, (proc, fh) in list(self.children.items()):
            rc = proc.poll()
            if rc is None:
                continue
            fh.close()
            del self.children[jid]
            with self.store.edit() as st:
                j = st["jobs"][jid]
                j["finished"] = now()
                j.pop("pid", None)
                j.pop("cancel_requested", None)  # finished before the cancel was handled
                if rc == 0 or (rc == 1 and self._wrote_result(j)):  # 1 = a check FAILed; a crash also exits 1
                    j["state"] = "done"
                    for k in ("retry", "retry_after", "error"):
                        j.pop(k, None)
                    j["result"] = {"rc": rc} if is_script(j) else self._result(j, rc)
                    self.store.event("done", jid, **{k: v for k, v in j["result"].items() if k != "n_total"})
                    self._succeeded(st)
                    self._emit(f"{jid} done ({label(j)})")
                else:
                    last = [ln for ln in tail(self.store.log_path(jid), 3) if ln.strip()]
                    what = "script" if is_script(j) else "vexp run"
                    self._failed(st, j, f"{what} exited {rc}: " + (last[-1].strip() if last else "")[-300:], rc=rc)

    def _launch(self, jid: str) -> None:
        with self.store.edit() as st:
            st["jobs"][jid]["tries"] = st["jobs"][jid].get("tries", 0) + 1  # hook failures count as tries
            j = dict(st["jobs"][jid])
        if is_script(j):
            return self._launch_script(j)
        try:
            for name in self.cfg["pre_job"]:
                if name not in PRE_JOB:
                    raise RuntimeError(f"pre_job hook {name!r} is not registered (have: {', '.join(sorted(PRE_JOB)) or 'none'})")
                PRE_JOB[name](self.ws, j)
            rid = runner.run_id_for(self.ws, j["bench"], j["model"], j["split"], j["protocol"])[0]
        except BaseException as e:  # ConfigError is a SystemExit: a job's problem, never the daemon's
            if isinstance(e, KeyboardInterrupt):
                raise
            with self.store.edit() as st:
                self._failed(st, st["jobs"][jid], f"before start: {type(e).__name__}: {e}")
            return
        svc = self.services.get(j.get("service") or "")
        threads = j.get("concurrency") or (svc or {}).get("slots")  # alone, a job may fill its service's budget
        cmd = [sys.executable, "-m", "vexp", "run", "-b", j["bench"], "-p", j["protocol"], "-m", j["model"],
               "-s", j["split"]] + (["-j", str(threads)] if threads else [])
        env = self._env()
        if svc:
            ep = svc.get("endpoint") or {}
            if ep.get("base_urls") or ep.get("base_url"):  # several replicas: the job sends round robin
                env[serving.ENDPOINTS_ENV] = json.dumps({j["model"]: ep.get("base_urls") or ep["base_url"]})
            if svc.get("slots"):
                env[serving.INFLIGHT_DIR_ENV], env[serving.INFLIGHT_N_ENV] = svc["slots_dir"], str(svc["slots"])
        self.store.logs.mkdir(parents=True, exist_ok=True)
        fh = open(self.store.log_path(jid), "a")
        fh.write(f"\n===== {now()} {jid} attempt {j.get('attempts', 0) + 1}: {' '.join(cmd[2:])}\n")
        fh.flush()
        proc = subprocess.Popen(cmd, cwd=self.ws.root, env=env, stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        self.children[jid] = (proc, fh)
        with self.store.edit() as st:
            jj = st["jobs"][jid]
            jj.update(pid=proc.pid, host=self.host, run_id=rid, attempts=jj.get("attempts", 0) + 1,
                      done_at_start=done_count(self.ws, rid))
            self.store.event("started", jid, pid=proc.pid, run_id=rid)
        self._emit(f"{jid} started (pid {proc.pid}): {rid}")

    def _env(self) -> dict:
        env = {**os.environ, "VEXP_SITE": self.ws.site.name, "VEXP_WORKSPACE": str(self.ws.root),
               "PYTHONUNBUFFERED": "1",  # the job log is current, and a traceback is its last line
               "PYTHONPATH": os.pathsep.join(filter(None, [str(Path(__file__).resolve().parents[1]),
                                                            os.environ.get("PYTHONPATH")]))}
        for k in (serving.ENDPOINTS_ENV, serving.INFLIGHT_DIR_ENV, serving.INFLIGHT_N_ENV):
            env.pop(k, None)
        return env

    def _launch_script(self, j: dict) -> None:
        jid = j["id"]
        try:
            info = script_check(self.ws, j["script"])
            if info["blob"] != j.get("blob"):
                raise ConfigError(f"{j['script']} changed since it was queued (blob {(j.get('blob') or '?')[:12]} -> "
                                  f"{info['blob'][:12]}); `vexp queue add --script` it again to run the new version")
            argv = info["argv0"] + check_args(j["args"])
        except BaseException as e:  # ConfigError is a SystemExit: a job's problem, never the daemon's
            if isinstance(e, KeyboardInterrupt):
                raise
            with self.store.edit() as st:
                self._failed(st, st["jobs"][jid], f"before start: {e}")
            return
        devices = [str(g) for g in j.get("devices") or []]
        env = {**self._env(), "VEXP_JOB": jid, "VEXP_STORAGE": str(self.ws.storage),
               "CUDA_VISIBLE_DEVICES": ",".join(devices)}  # no GPU asked: none visible
        self.store.logs.mkdir(parents=True, exist_ok=True)
        fh = open(self.store.log_path(jid), "a")
        fh.write(f"\n===== {now()} {jid} attempt {j.get('attempts', 0) + 1}: CUDA_VISIBLE_DEVICES="
                 f"{','.join(devices)} {shlex.join([j['script'], *j['args']])} (commit {info['commit'][:10]})\n")
        fh.flush()
        proc = subprocess.Popen(argv, cwd=self.ws.root, env=env, stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        self.children[jid] = (proc, fh)
        with self.store.edit() as st:
            jj = st["jobs"][jid]
            jj.update(pid=proc.pid, host=self.host, attempts=jj.get("attempts", 0) + 1)
            self.store.event("started", jid, pid=proc.pid, kind="script", script=j["script"], args=j["args"],
                             commit=info["commit"], devices=devices)
        self._emit(f"{jid} started (pid {proc.pid}): {label(j)} on GPUs {','.join(devices) or 'none'}")

    def _script_gpus(self, st: dict) -> list[int] | None:
        """Idle GPU ids for script jobs, or None when unknown. Asked only when a queued script job needs GPUs."""
        t = time.time()
        if not any(is_script(j) and j.get("gpus", 0) > 0 and eligible(j, t) for j in st["jobs"].values()):
            return []
        idle = self._idle_gpus()
        if idle is None and "idle-script" not in self._warned:
            self._warned.add("idle-script")
            self._emit("WARN cannot tell which GPUs are idle (no nvidia-smi and the backend has no idle_gpus): "
                       "script jobs that need GPUs wait")
        return idle

    def _pick(self, st: dict, idle: list[int] | None = None) -> list[str]:
        running = [j for j in st["jobs"].values() if j["state"] == "running"]
        slots = self.cfg["max_jobs"] - len(running)
        gpus_free = None if self.ws.site.gpu_limit is None else self.ws.site.gpu_limit - sum(j.get("gpus", 0) for j in running)
        picked = []
        t = time.time()
        queue = sorted((j for j in st["jobs"].values() if eligible(j, t)), key=_order)
        # served models: job slots are shared by the ready services that have work, so one high-priority
        # group cannot hold every slot while other loaded models idle; slots no one else can use are free
        ready = {k for k, v in self.services.items() if v["state"] == "ready"}
        wanting = {g["key"] for j in queue if (g := self._group(j)) and g["key"] in ready}
        wanting |= {j.get("service") for j in running if j.get("service") in ready}
        share = -(-self.cfg["max_jobs"] // len(wanting)) if len(wanting) > 1 else None
        per_svc: dict[str, int] = {}
        for r in running:
            if r.get("service"):
                per_svc[r["service"]] = per_svc.get(r["service"], 0) + 1
        held = {int(g) for v in self.services.values() for g in v["gpus"]}
        taken = held | {int(g) for r in running for g in r.get("devices") or []}
        avail = [g for g in (idle or []) if g not in taken]
        for pass_ in ((0, 1) if share else (1,)):
          for j in queue:
            if slots <= 0:
                break
            if j["state"] != "queued":
                continue
            if gpus_free is not None and j.get("gpus", 0) > gpus_free:
                continue  # a smaller job may still fit
            if is_script(j):
                n = j.get("gpus", 0)
                # GPUs services hold count against gpu_limit too, and the job gets idle GPUs no one holds
                if n and (len(avail) < n or (gpus_free is not None and n > gpus_free - len(held))):
                    continue
                if _key(j) in {_key(r) for r in running}:
                    continue
                j["devices"], avail = avail[:n], avail[n:]
                j.pop("service", None)
                j.update(state="running", started=now())
                j.pop("finished", None)
                running.append(j)
                picked.append(j["id"])
                slots -= 1
                if gpus_free is not None:
                    gpus_free -= n
                continue
            busy = {_key(r) for r in running}
            if _key(j) in busy:
                continue
            g = self._group(j)
            if g:  # a served model: only once its service is ready (not starting, not draining)
                if self.services.get(g["key"], {}).get("state") != "ready":
                    continue
                if pass_ == 0 and per_svc.get(g["key"], 0) >= share:
                    continue
                j["service"] = g["key"]
                per_svc[g["key"]] = per_svc.get(g["key"], 0) + 1
            else:
                j.pop("service", None)
            j.update(state="running", started=now())
            j.pop("finished", None)
            running.append(j)
            picked.append(j["id"])
            slots -= 1
            if gpus_free is not None:
                gpus_free -= j.get("gpus", 0)
        return picked

    def step(self) -> bool:
        """One pass; False when the daemon should exit."""
        self._reap()
        with self.store.edit() as st:
            st["daemon"]["heartbeat"] = now()
            cancels = [jid for jid in self.children if st["jobs"][jid].get("cancel_requested")]
            stop = "now" if self.signalled else st.get("stop")
            paused = st.get("paused")
        for jid in cancels:
            self._kill(jid)
            with self.store.edit() as st:
                j = st["jobs"][jid]
                j.update(state="cancelled", finished=now())
                j.pop("pid", None)
                j.pop("cancel_requested", None)
                self.store.event("cancelled", jid, done=done_count(self.ws, j["run_id"]), n=j.get("n_total"))
            self._emit(f"{jid} cancelled" + ("" if is_script(j) else f"; finished samples kept in {j['run_id']}"))
        if stop == "now":
            for jid in list(self.children):
                self._kill(jid)
                with self.store.edit() as st:
                    j = st["jobs"][jid]
                    j["state"] = "queued"
                    j.pop("pid", None)
                    self.store.event("requeued", jid, reason="daemon stopped with --now")
                self._emit(f"{jid} interrupted and queued again")
            return False
        if stop == "drain":
            return bool(self.children)
        if self.backend:
            self._gcache = {}  # model specs are re-read every pass
            self._services(self.store.read(), starting_allowed=not paused)
            self._publish_services()
        if not paused:
            idle = self._script_gpus(self.store.read())
            with self.store.edit() as st:
                picked = self._pick(st, idle)
            for jid in picked:
                self._launch(jid)
        return True

    def idle(self) -> bool:
        st = self.store.read()
        return not self.children and (st.get("paused") or not any(j["state"] == "queued" for j in st["jobs"].values()))

    def run(self, exit_when_empty: bool = False) -> int:
        self._claim()
        saved = {}
        if threading_main():
            for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
                saved[sig] = signal.signal(sig, self._on_signal)
        try:
            while self.step():
                if exit_when_empty and self.idle():
                    break
                time.sleep(self.poll)
        finally:
            for jid in list(self.children):  # never leave orphans: an exception kills only our children
                self._kill(jid)
                with self.store.edit() as st:
                    st["jobs"][jid]["state"] = "queued"
                    self.store.event("requeued", jid, reason="daemon exited")
            for key in list(self.services):  # the daemon's services end with it: GPUs are freed
                self._down(key, "daemon exited")
            with self.store.edit() as st:
                st["services"] = {}
                if st.get("daemon", {}) and st["daemon"].get("pid") == self.pid:
                    st["daemon"] = None
                st["stop"] = None
                self.store.event("daemon_exit", pid=self.pid)
            self._emit("daemon exited")
            for sig, h in saved.items():
                signal.signal(sig, h)
        return 0

    def _on_signal(self, signum, frame) -> None:
        self.signalled = True


def threading_main() -> bool:
    import threading
    return threading.current_thread() is threading.main_thread()


def wait_job(ws: Workspace, ref: str, max_wait: float, poll: float = 15.0) -> int:
    """Block until a job reaches a final state: 0 done, 1 failed, 0 skipped / cancelled, 3 still running."""
    t0 = time.time()
    while True:
        j = job_of(Store(ws).read(), ref)
        if j["state"] in TERMINAL:
            print(f"{j['id']} {j['state']}: {label(j)}")
            return 1 if j["state"] == "failed" else 0
        if time.time() - t0 > max_wait:
            pr = progress(ws, j)
            done = "" if is_script(j) else f" ({pr['done']}/{pr['n']})"
            print(f"{j['id']} still {j['state']}{done} after {int(max_wait)}s; call again")
            return 3
        time.sleep(min(poll, max(0.05, max_wait / 4)))


def is_job_ref(s: str) -> bool:
    return bool(JOB_RE.fullmatch(s))


__all__ = ["Store", "Daemon", "add", "add_script", "skip", "cancel", "requeue", "edit_priority", "set_flag", "ls", "show",
           "runlog_entry", "start_detached", "wait_job", "is_job_ref"]
