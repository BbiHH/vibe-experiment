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

Hook: `[queue] pre_job = ["name", ...]` calls functions registered with `@register_pre_job("name")`,
`fn(ws, job) -> None`, before each job; raising fails the job with the message. This is where a
workspace ensures its model endpoint is up (vexp does not serve models yet).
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

from . import __version__, checks, confirm, manifests, runner
from .config import ConfigError, Workspace
from .io import append_jsonl, read_json, read_jsonl, write_json
from .registry import PRE_JOB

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


def _key(j: dict) -> tuple:
    return j["bench"], j["protocol"], j["model"], j["split"]


def queue_settings(ws: Workspace) -> dict:
    q = ws.data.get("queue", {})
    hooks = q.get("pre_job", [])
    return {"max_jobs": max(1, int(q.get("max_jobs", 1))), "poll_s": float(q.get("poll_s", 2.0)),
            "pre_job": [hooks] if isinstance(hooks, str) else list(hooks)}


# ------------------------------------------------------------------ add / control

def add(ws: Workspace, combos: list[tuple[str, str, str, str]], priority: int = 0, concurrency: int | None = None,
        gpus: int = 0, note: str | None = None) -> list[tuple[str, str]]:
    """Enqueue one job per combination; same gate as `vexp run`. Returns [(job id or '-', message)]."""
    limit = ws.site.gpu_limit
    if gpus < 0 or (limit is not None and gpus > limit):
        raise ConfigError(f"--gpus {gpus}: site {ws.site.name} allows at most {limit} GPU(s) (gpu_limit)")
    resolved = []
    for b, p, m, s in combos:  # check every combination before adding any, like `vexp run`
        rid, _, _, p = runner.run_id_for(ws, b, m, s, p)
        confirm.require(ws, b, p, m, s)
        confirm.require_phase(ws, s)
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
    return (f"{j['id']} cancel requested; the daemon stops only this job within a few seconds, finished "
            f"samples are kept (`vexp queue requeue {j['id']}` resumes it)"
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
        for k in ("finished", "cancel_requested", "error", "pid", "host", "result"):
            j.pop(k, None)
        j["state"] = "queued"
        store.event("requeued", j["id"])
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
        store.event({"paused": "paused" if value else "resumed", "stop": f"stop_{value}"}[flag])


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
    lines = [f"daemon: {daemon_status(st)['text']}" + ("" if not st.get("paused") else "  [queue PAUSED]"),
             "jobs: " + ", ".join(f"{counts[s]} {s}" for s in STATES if counts[s]) if jobs else "jobs: none"]
    if not show_all:
        recent = [j for j in jobs if j["state"] not in TERMINAL][:] + [j for j in jobs if j["state"] in TERMINAL][-10:]
        jobs = sorted(recent, key=lambda j: j["seq"])
    if not jobs:
        return "\n".join(lines)
    order = {j["id"]: i + 1 for i, j in enumerate(sorted((j for j in jobs if j["state"] == "queued"),
                                                         key=lambda j: (-j["priority"], j["seq"])))}
    lines += ["", "| job | state | prio | next | bench / protocol / model / split | progress | errors | elapsed | ETA | result |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for j in jobs:
        pr = progress(ws, j)
        res = j.get("result") or {}
        acc = res.get("accuracy")
        result = (f"acc {acc:.3f}" if isinstance(acc, (int, float)) else "") + (f" checks {res['checks']}" if res.get("checks") else "")
        if j["state"] == "failed":
            result = (j.get("error") or "")[:60]
        elif j["state"] in ("skipped", "cancelled") and j.get("note"):
            result = j["note"][:60]
        state = j["state"] + (" (cancelling)" if j.get("cancel_requested") and j["state"] == "running" else "")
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
    out = [f"{j['id']}  {j['state']}" + ("  (cancel requested)" if j.get("cancel_requested") else ""),
           f"  run       {j['run_id']}",
           f"  combo     bench {j['bench']}, protocol {j['protocol']}, model {j['model']}, split {j['split']}",
           f"  priority  {j['priority']}   gpus {j.get('gpus', 0)}   concurrency {j.get('concurrency') or 'default'}",
           f"  progress  {pr['done']}/{pr['n']} samples, {pr['errors']} error(s), elapsed {_dur(pr['elapsed'])}, ETA {_dur(pr['eta'])}",
           f"  times     added {j.get('added')}  started {j.get('started', '-')}  finished {j.get('finished', '-')}",
           f"  attempts  {j.get('attempts', 0)}" + (f"   pid {j['pid']} on {j.get('host')}" if j.get("pid") else "")]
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
        base = f"- {jid} {j['state']} `{j['run_id']}`"
        if j["state"] == "done":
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
                    if j.pop("cancel_requested", None):  # the cancel asked for while no daemon ran
                        j.update(state="cancelled", finished=now())
                        self.store.event("cancelled", j["id"], reason="cancel requested while the daemon was gone")
                    else:
                        j["state"] = "queued"
                        self.store.event("requeued", j["id"], reason="daemon was gone")
            self.store.event("daemon_start", pid=self.pid, host=self.host)
        self._emit(f"daemon started (pid {self.pid}, max_jobs {self.cfg['max_jobs']}, "
                   f"gpu_limit {self.ws.site.gpu_limit})")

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
                if rc in (0, 1):
                    j["state"] = "done"
                    j["result"] = self._result(j, rc)
                    self.store.event("done", jid, **{k: v for k, v in j["result"].items() if k != "n_total"})
                else:
                    j["state"] = "failed"
                    j["error"] = f"vexp run exited {rc}: " + " | ".join(tail(self.store.log_path(jid), 3))[-300:]
                    self.store.event("failed", jid, rc=rc)
            self._emit(f"{jid} {j['state']} ({j['run_id']})")

    def _launch(self, jid: str) -> None:
        with self.store.edit() as st:
            j = dict(st["jobs"][jid])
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
                jj = st["jobs"][jid]
                jj.update(state="failed", finished=now(), error=f"before start: {type(e).__name__}: {e}"[:500])
                self.store.event("failed", jid, error=jj["error"])
            self._emit(f"{jid} failed before start: {e}")
            return
        cmd = [sys.executable, "-m", "vexp", "run", "-b", j["bench"], "-p", j["protocol"], "-m", j["model"],
               "-s", j["split"]] + (["-j", str(j["concurrency"])] if j.get("concurrency") else [])
        env = {**os.environ, "VEXP_SITE": self.ws.site.name, "VEXP_WORKSPACE": str(self.ws.root),
               "PYTHONPATH": os.pathsep.join(filter(None, [str(Path(__file__).resolve().parents[1]),
                                                            os.environ.get("PYTHONPATH")]))}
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

    def _pick(self, st: dict) -> list[str]:
        running = [j for j in st["jobs"].values() if j["state"] == "running"]
        slots = self.cfg["max_jobs"] - len(running)
        gpus_free = None if self.ws.site.gpu_limit is None else self.ws.site.gpu_limit - sum(j.get("gpus", 0) for j in running)
        picked = []
        for j in sorted((j for j in st["jobs"].values() if j["state"] == "queued"),
                        key=lambda j: (-j["priority"], j["seq"])):
            if slots <= 0:
                break
            if gpus_free is not None and j.get("gpus", 0) > gpus_free:
                continue  # a smaller job may still fit
            busy = {_key(r) for r in running}
            if _key(j) in busy:
                continue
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
            self._emit(f"{jid} cancelled; finished samples kept in {j['run_id']}")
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
        if not paused:
            with self.store.edit() as st:
                picked = self._pick(st)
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
            with self.store.edit() as st:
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
            print(f"{j['id']} {j['state']}: {j['run_id']}")
            return 1 if j["state"] == "failed" else 0
        if time.time() - t0 > max_wait:
            pr = progress(ws, j)
            print(f"{j['id']} still {j['state']} ({pr['done']}/{pr['n']}) after {int(max_wait)}s; call again")
            return 3
        time.sleep(min(poll, max(0.05, max_wait / 4)))


def is_job_ref(s: str) -> bool:
    return bool(JOB_RE.fullmatch(s))


__all__ = ["Store", "Daemon", "add", "skip", "cancel", "requeue", "edit_priority", "set_flag", "ls", "show",
           "runlog_entry", "start_detached", "wait_job", "is_job_ref"]
