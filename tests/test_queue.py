"""Job queue: state transitions, priority order, skip / cancel of one job, confirmation gate on add,
resume after cancel, stop / pause, pre-job hook, wait and RUNLOG draft."""
import json
import threading
import time

import pytest

from vexp import cli, config, jobqueue
from vexp.config import ConfigError
from vexp.io import read_jsonl

SLOW_PLUGIN = '''
import time
from pathlib import Path
from vexp import register_model_kind
from vexp.registry import MODEL_KINDS

MODEL_KINDS.pop("slow", None)  # each test workspace loads its own copy of this plugin


@register_model_kind("slow")
def _slow(spec):
    """Answers at once until `calls` reaches `block_after`, then blocks while <storage>/block exists."""
    root = Path(spec["state_dir"])
    def call(prompt, extra):
        calls = root / "calls"
        n = int(calls.read_text()) + 1 if calls.exists() else 1
        calls.write_text(str(n))
        if n > int(spec.get("block_after", 2)):
            t0 = time.time()
            while (root / "block").exists() and time.time() - t0 < 60:
                time.sleep(0.05)
        return {"text": "Answer: A"}
    return call
'''


def _ws():
    return config.load()


def _daemon(poll=0.05):
    return jobqueue.Daemon(_ws(), poll=poll, log=lambda *_: None)


def _jobs():
    return jobqueue.Store(_ws()).read()["jobs"]


def _started_order():
    return [e["job"] for e in jobqueue.Store(_ws()).events() if e["event"] == "started"]


def _until(cond, timeout=30):
    t0 = time.time()
    while not cond():
        assert time.time() - t0 < timeout, "timed out"
        time.sleep(0.05)


@pytest.fixture
def qws(ws_dir):
    cli.main(["freeze", "toy"])
    return ws_dir


@pytest.fixture
def slow(qws):
    st = qws / "storage"
    (qws / "plugins").mkdir(exist_ok=True)
    (qws / "plugins/slow.py").write_text(SLOW_PLUGIN)
    (qws / "models/slow-a.toml").write_text(f'kind = "slow"\nmodel = "slow"\nstate_dir = "{st}"\nblock_after = 2\n')
    (st / "block").write_text("")
    return st


def test_add_expands_combinations_and_runs_by_priority_then_fifo(qws, capsys):
    assert cli.main(["queue", "add", "-b", "toy", "-m", "mock-a,mock-b", "-s", "smoke,quick"]) == 0
    assert set(_jobs()) == {"j1", "j2", "j3", "j4"}
    assert {(j["model"], j["split"]) for j in _jobs().values()} == {
        ("mock-a", "smoke"), ("mock-a", "quick"), ("mock-b", "smoke"), ("mock-b", "quick")}
    assert all(j["state"] == "queued" for j in _jobs().values())
    cli.main(["queue", "edit", "j3", "--priority", "5"])
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "standard", "--priority", "5"])   # j5
    assert cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "quick"]) == 0              # duplicate
    assert "already in the queue as j2" in capsys.readouterr().out and len(_jobs()) == 5
    _daemon().run(exit_when_empty=True)
    assert _started_order() == ["j3", "j5", "j1", "j2", "j4"]
    js = _jobs()
    assert all(j["state"] == "done" for j in js.values())
    assert js["j2"]["result"]["n_scored"] == 32 and js["j2"]["result"]["checks"] in ("PASS", "WARN")
    assert jobqueue.done_count(_ws(), js["j5"]["run_id"]) == 64
    capsys.readouterr()
    cli.main(["queue", "ls"])
    out = capsys.readouterr().out
    assert "5 done" in out and "32/32" in out and "daemon: not running" in out


def test_confirmation_gate_on_add(qws, capsys):
    p = qws / "benches/toy.toml"
    p.write_text(p.read_text().replace("Answer with the option", "Reply with the option", 1))
    assert cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "smoke,quick"]) == 2
    assert "not confirmed by the researcher: bench toy" in capsys.readouterr().err
    assert _jobs() == {}                                        # nothing added when one combination fails
    assert cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "smoke"]) == 0
    assert len(_jobs()) == 1
    assert cli.main(["queue", "add", "-b", "toy", "-m", "nope", "-s", "smoke"]) == 2   # unknown model


def test_skip_one_job_leaves_the_others(qws, capsys):
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a,mock-b", "-s", "smoke"])
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "quick"])
    assert cli.main(["queue", "skip", "j2", "--note", "不想跑"]) == 0
    _daemon().run(exit_when_empty=True)
    js = _jobs()
    assert js["j2"]["state"] == "skipped" and js["j2"]["note"] == "不想跑"
    assert js["j1"]["state"] == js["j3"]["state"] == "done"
    assert _started_order() == ["j1", "j3"]
    assert cli.main(["queue", "skip", "j1"]) == 2               # only queued jobs can be skipped
    assert "only a queued job" in capsys.readouterr().err
    assert cli.main(["queue", "skip", "j99"]) == 2


def test_cancel_one_running_job_then_resume(slow, capsys):
    ws = _ws()
    cli.main(["queue", "add", "-b", "toy", "-m", "slow-a", "-s", "smoke", "-j", "1"])           # j1 blocks after 2
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "smoke"])                      # j2
    d = _daemon()
    t = threading.Thread(target=d.run, kwargs={"exit_when_empty": True})
    t.start()
    try:
        _until(lambda: _jobs()["j1"]["state"] == "running" and jobqueue.done_count(ws, _jobs()["j1"]["run_id"]) >= 2)
        assert cli.main(["queue", "cancel", "j1", "--note", "换个设置"]) == 0
        _until(lambda: _jobs()["j1"]["state"] == "cancelled")
    finally:
        t.join(60)
    assert not t.is_alive()
    js = _jobs()
    assert js["j1"]["state"] == "cancelled" and js["j2"]["state"] == "done"     # the other job still ran
    rid = js["j1"]["run_id"]
    assert jobqueue.done_count(ws, rid) == 2                                    # finished samples kept
    (slow / "block").unlink()
    assert cli.main(["queue", "requeue", "j1"]) == 0
    _daemon().run(exit_when_empty=True)
    js = _jobs()
    assert js["j1"]["state"] == "done" and js["j1"]["attempts"] == 2
    assert js["j1"]["result"]["n_scored"] == 4
    log = (ws.storage / "queue/logs/j1.log").read_text()
    assert "4 samples, 2 done" in log                                           # resumed, not restarted
    capsys.readouterr()
    cli.main(["queue", "log"])
    out = capsys.readouterr().out
    assert "j1 done" in out and "j2 done" in out


def test_cancel_queued_and_finished_jobs(qws, capsys):
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a,mock-b", "-s", "smoke"])
    assert cli.main(["queue", "cancel", "j1"]) == 0
    assert _jobs()["j1"]["state"] == "cancelled"
    _daemon().run(exit_when_empty=True)
    assert _jobs()["j2"]["state"] == "done"
    assert cli.main(["queue", "cancel", "j2"]) == 2
    assert "nothing to cancel" in capsys.readouterr().err
    assert cli.main(["queue", "requeue", "j1"]) == 0
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "smoke"])       # duplicate of a queued job
    assert len(_jobs()) == 2


def test_pause_resume_and_stop(slow, capsys):
    ws = _ws()
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "smoke"])
    cli.main(["queue", "pause"])
    _daemon().run(exit_when_empty=True)                         # paused: nothing starts, the daemon exits
    assert _jobs()["j1"]["state"] == "queued"
    cli.main(["queue", "resume"])
    cli.main(["queue", "add", "-b", "toy", "-m", "slow-a", "-s", "smoke", "-j", "1", "--priority", "1"])  # j2
    t = threading.Thread(target=_daemon().run)
    t.start()
    try:
        _until(lambda: _jobs()["j2"]["state"] == "running" and jobqueue.done_count(ws, _jobs()["j2"]["run_id"]) >= 2)
        capsys.readouterr()
        assert cli.main(["queue", "stop", "--now"]) == 0
    finally:
        t.join(60)
    assert not t.is_alive()
    js = _jobs()
    assert js["j2"]["state"] == "queued" and js["j1"]["state"] == "queued"     # interrupted job is queued again
    st = jobqueue.Store(ws).read()
    assert st["daemon"] is None and st["stop"] is None
    cli.main(["queue", "stop"])
    assert "no queue daemon is running" in capsys.readouterr().out


def test_dead_daemon_jobs_are_requeued(qws):
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "smoke"])
    store = jobqueue.Store(_ws())
    with store.edit() as st:
        st["jobs"]["j1"].update(state="running", pid=999999)
        st["daemon"] = {"pid": 999999, "host": jobqueue.socket.gethostname(), "started": "x", "heartbeat": "x"}
    assert not jobqueue.daemon_status(store.read())["alive"]
    _daemon().run(exit_when_empty=True)
    assert _jobs()["j1"]["state"] == "done"
    assert any(e["event"] == "requeued" and e.get("reason") == "daemon was gone" for e in store.events())
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-b", "-s", "smoke"])           # j2: cancel while no daemon
    with store.edit() as st:
        st["jobs"]["j2"].update(state="running", pid=999999)
    assert cli.main(["queue", "cancel", "j2"]) == 0
    _daemon().run(exit_when_empty=True)
    assert _jobs()["j2"]["state"] == "cancelled"


def test_queue_is_a_remote_verb(qws):
    from vexp import remote
    cfg = qws / "vexp.toml"
    cfg.write_text(cfg.read_text() + '\n[sites.gpu]\nhost = "my-gpu-box"\nworkspace = "/abs/path/ws"\nstorage = "/abs/path/st"\n')
    cmd = remote.build(_ws(), "gpu", ["queue", "skip", "j3", "--note", "不想跑"])
    assert cmd[-2] == "my-gpu-box" and "vexp queue skip j3 --note" in cmd[-1]


def test_pre_job_hook_and_gpu_limit(qws, capsys):
    (qws / "plugins").mkdir(exist_ok=True)
    (qws / "plugins/hook.py").write_text(
        "from vexp import register_pre_job\n"
        "from vexp.registry import PRE_JOB\n"
        "PRE_JOB.pop('ensure_model_test', None)\n"
        "@register_pre_job('ensure_model_test')\n"
        "def ensure(ws, job):\n"
        "    if job['model'] == 'mock-b':\n"
        "        raise RuntimeError('endpoint for mock-b is down')\n")
    cfg = qws / "vexp.toml"
    cfg.write_text(cfg.read_text() + '\n[queue]\nmax_jobs = 2\npre_job = "ensure_model_test"\nretry_delay_s = 0\n')
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a,mock-b", "-s", "smoke"])
    _daemon().run(exit_when_empty=True)
    js = _jobs()
    assert js["j1"]["state"] == "done"
    assert js["j2"]["state"] == "failed" and "endpoint for mock-b is down" in js["j2"]["error"]
    cfg.write_text(cfg.read_text().replace('role = "dev"', 'role = "dev"\ngpu_limit = 2', 1))
    assert cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "quick", "--gpus", "3"]) == 2
    assert "gpu_limit" in capsys.readouterr().err


def test_gpu_budget_limits_concurrent_jobs(qws):
    cfg = qws / "vexp.toml"
    cfg.write_text(cfg.read_text().replace('role = "dev"', 'role = "dev"\ngpu_limit = 2', 1)
                   + '\n[queue]\nmax_jobs = 3\n')
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a,mock-b", "-s", "smoke", "--gpus", "2"])
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "quick", "--gpus", "0"])
    d = _daemon()
    d._claim()
    try:
        with d.store.edit() as st:
            picked = d._pick(st)
        assert picked == ["j1", "j3"]                            # j2 (2 GPUs) waits; a 0-GPU job fits
    finally:
        d.children.clear()


def test_wait_on_job_and_runlog_append(qws, capsys):
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "smoke"])
    assert cli.main(["wait", "j1", "--max-wait", "0"]) == 3
    _daemon().run(exit_when_empty=True)
    assert cli.main(["wait", "j1", "--max-wait", "5"]) == 0
    capsys.readouterr()
    assert cli.main(["queue", "log", "--title", "夜间批次", "--append"]) == 0
    runlog = (qws / "RUNLOG.md").read_text()
    assert "夜间批次" in runlog and "j1 done" in runlog
    cli.main(["queue", "log"])
    assert "no job finished since the last entry" in capsys.readouterr().out
    cli.main(["queue", "show", "j1"])
    out = capsys.readouterr().out
    assert "4/4 samples" in out and "started" in out and "==> PASS" in out


def test_errors_are_not_jobs_failures(qws):
    (qws / "models/broken.toml").write_text('kind = "openai"\nmodel = "x"\nbase_url = "http://127.0.0.1:9"\n')
    cfg = qws / "vexp.toml"
    cfg.write_text(cfg.read_text().replace("retry_backoff_s = 0\n", "retry_backoff_s = 0\nretries = 0\n"))
    cli.main(["queue", "add", "-b", "toy", "-m", "broken", "-s", "smoke"])
    _daemon().run(exit_when_empty=True)
    j = _jobs()["j1"]
    assert j["state"] == "done" and j["result"]["n_error"] == 4 and j["result"]["n_scored"] == 0


def test_truncated_last_line_is_tolerated(tmp_path):
    p = tmp_path / "x.jsonl"
    p.write_text('{"a": 1}\n{"a": 2')
    assert read_jsonl(p, tolerate_truncated_tail=True) == [{"a": 1}]
    with pytest.raises(ValueError):
        read_jsonl(p)
    p.write_text('{"a": 1\n{"a": 2}\n')
    with pytest.raises(ValueError):
        read_jsonl(p, tolerate_truncated_tail=True)


def test_job_refs(qws):
    assert jobqueue.is_job_ref("j12") and not jobqueue.is_job_ref("vexp-run-toy")
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "smoke"])
    assert jobqueue.job_of(jobqueue.Store(_ws()).read(), "1")["id"] == "j1"
    with pytest.raises(ConfigError):
        jobqueue.job_of(jobqueue.Store(_ws()).read(), "j7")


# ------------------------------------------------------------------ retry and circuit breaker

HOOK = """
from pathlib import Path
from vexp import register_pre_job
from vexp.registry import PRE_JOB

PRE_JOB.pop("flaky", None)


@register_pre_job("flaky")
def flaky(ws, job):
    rule = (ws.storage / "rule.txt").read_text().strip()
    seen = ws.storage / f"seen-{job['id']}"
    n = int(seen.read_text()) + 1 if seen.exists() else 1
    seen.write_text(str(n))
    if rule == "first-try" and job["model"] == "mock-b" and n == 1:
        raise RuntimeError("endpoint warming up")
    if rule == "always-b" and job["model"] == "mock-b":
        raise RuntimeError("endpoint for mock-b is down")
    if rule == "always":
        raise RuntimeError(f"no such file /abs/path/{job['id']}/config.json (try {n})")
    if rule == "mixed":
        raise RuntimeError("disk full" if job["model"] == "mock-a" else "endpoint down")
"""


def _hook_ws(qws, rule, **queue):
    (qws / "plugins").mkdir(exist_ok=True)
    (qws / "plugins/flaky.py").write_text(HOOK)
    (qws / "storage/rule.txt").write_text(rule)
    q = {"max_jobs": 1, "pre_job": "flaky", "retry_delay_s": 0, **queue}
    cfg = qws / "vexp.toml"
    cfg.write_text(cfg.read_text() + "\n[queue]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in q.items()))


def test_failed_job_is_retried_behind_the_other_queued_jobs(qws):
    _hook_ws(qws, "first-try", breaker_failures=0)
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-b", "-s", "smoke", "--priority", "5"])   # j1 fails once
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "smoke,quick"])                 # j2, j3
    _daemon().run(exit_when_empty=True)
    assert _started_order() == ["j2", "j3", "j1"]          # the retry waited behind the fresh jobs
    js = _jobs()
    assert all(j["state"] == "done" for j in js.values())
    assert js["j1"]["tries"] == 2 and "error" not in js["j1"]
    fails = [e for e in jobqueue.Store(_ws()).events() if e["event"] == "failed"]
    assert len(fails) == 1 and fails[0]["retry"] is True


def test_max_attempts_then_failed(qws):
    _hook_ws(qws, "always-b", max_attempts=2, breaker_failures=0)
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a,mock-b", "-s", "smoke"])
    _daemon().run(exit_when_empty=True)
    js = _jobs()
    assert js["j1"]["state"] == "done"
    assert js["j2"]["state"] == "failed" and js["j2"]["tries"] == 2
    assert "endpoint for mock-b is down" in js["j2"]["error"]
    assert sum(e["event"] == "failed" for e in jobqueue.Store(_ws()).events()) == 2
    cli.main(["queue", "requeue", "j2"])                   # a manual requeue gets fresh tries
    assert _jobs()["j2"]["tries"] == 0


def test_growing_retry_delay(qws):
    _hook_ws(qws, "always-b", max_attempts=3, retry_delay_s=100, breaker_failures=0)
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-b", "-s", "smoke"])
    d = _daemon()
    d._claim()
    try:
        d.step()
        j = _jobs()["j1"]
        assert j["state"] == "queued" and j["retry"] and j["tries"] == 1
        assert not jobqueue.eligible(j)                    # waits ~100 s before it may start again
        assert jobqueue.eligible(j, time.time() + 101)
        with d.store.edit() as st:                         # pretend the delay is over
            st["jobs"]["j1"]["retry_after"] = jobqueue.now()
        d.step()
        j = _jobs()["j1"]
        wait = jobqueue._t(j["retry_after"]) - time.time()
        assert j["tries"] == 2 and 150 < wait <= 200       # doubled
    finally:
        d.children.clear()


def test_crash_is_a_failure_not_done(qws):
    (qws / "plugins").mkdir(exist_ok=True)
    (qws / "plugins/crash.py").write_text(
        "from vexp import register_model_kind\nfrom vexp.registry import MODEL_KINDS\n"
        "MODEL_KINDS.pop('crash', None)\n"
        "@register_model_kind('crash')\ndef make(spec):\n    raise RuntimeError('model failed to load')\n")
    (qws / "models/crash.toml").write_text('kind = "crash"\nmodel = "c"\n')
    cfg = qws / "vexp.toml"
    cfg.write_text(cfg.read_text() + "\n[queue]\nmax_attempts = 2\nretry_delay_s = 0\nbreaker_failures = 0\n")
    cli.main(["queue", "add", "-b", "toy", "-m", "crash", "-s", "smoke"])
    _daemon().run(exit_when_empty=True)
    j = _jobs()["j1"]
    assert j["state"] == "failed" and j["tries"] == 2 and "model failed to load" in j["error"]


def test_breaker_pauses_after_k_same_failures(qws, capsys):
    _hook_ws(qws, "always", max_attempts=1, breaker_failures=3)
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a,mock-b", "-s", "smoke,quick,standard"])   # 6 jobs
    _daemon().run(exit_when_empty=True)
    js = _jobs()
    assert sum(j["state"] == "failed" for j in js.values()) == 3          # not all six burnt
    assert sum(j["state"] == "queued" for j in js.values()) == 3
    st = jobqueue.Store(_ws()).read()
    assert st["paused"] and "3 consecutive failures with the same error" in st["paused_reason"]
    assert "no such file <path> (try #)" in st["paused_reason"]           # paths and numbers blurred
    capsys.readouterr()
    cli.main(["queue", "ls"])
    assert "queue PAUSED: 3 consecutive failures" in capsys.readouterr().out
    ev = [e for e in jobqueue.Store(_ws()).events() if e["event"] == "paused"]
    assert ev and ev[-1]["breaker"] is True
    cli.main(["queue", "resume"])
    st = jobqueue.Store(_ws()).read()
    assert not st["paused"] and st["paused_reason"] is None and st["breaker"]["count"] == 0


def test_breaker_ignores_mixed_failures(qws):
    _hook_ws(qws, "mixed", max_attempts=1, breaker_failures=2)
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "smoke"])
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-b", "-s", "smoke"])
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "quick"])
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-b", "-s", "quick"])
    _daemon().run(exit_when_empty=True)
    assert all(j["state"] == "failed" for j in _jobs().values())          # alternating errors: no pause
    assert not jobqueue.Store(_ws()).read()["paused"]


def test_success_resets_the_breaker(qws):
    _hook_ws(qws, "always-b", max_attempts=1, breaker_failures=2)
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-b", "-s", "smoke"])
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "-s", "smoke"])
    cli.main(["queue", "add", "-b", "toy", "-m", "mock-b", "-s", "quick"])
    _daemon().run(exit_when_empty=True)
    assert not jobqueue.Store(_ws()).read()["paused"]                     # fail, done, fail: never 2 in a row


def test_signature():
    a = jobqueue.signature("before start: OSError: /abs/path/x/7/cfg.json missing (try 2)\ntrace...")
    b = jobqueue.signature("before start: OSError: /abs/path/y/9/cfg.json missing (try 3)")
    assert a == b and "\n" not in a
    assert jobqueue.signature("disk full") != jobqueue.signature("endpoint down")
