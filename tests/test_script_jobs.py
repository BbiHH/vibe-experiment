"""Script jobs in the queue: git-tracked scripts only, arguments without a shell, CUDA_VISIBLE_DEVICES from idle
GPUs within gpu_limit (and never a service's), exit code -> done / failed, cancel / requeue, events."""
import json
import subprocess
import time

import pytest

from vexp import cli, config, jobqueue, serving
from vexp.config import ConfigError

SCRIPT = '''#!/bin/bash
# records how it was run, then exits with $EXIT_WITH (default 0); sleeps while <workspace>/block exists
python3 - "$@" <<'PY'
import json, os, sys, time
d = os.path.join(os.environ["VEXP_STORAGE"], "script-runs")
os.makedirs(d, exist_ok=True)
p = os.path.join(d, f"{time.time_ns()}-{os.getpid()}.json")
with open(p + ".tmp", "w") as f:
    json.dump({"args": sys.argv[1:], "cuda": os.environ.get("CUDA_VISIBLE_DEVICES"),
               "job": os.environ.get("VEXP_JOB"), "cwd": os.getcwd()}, f)
os.replace(p + ".tmp", p)
PY
while [ -e block ]; do sleep 0.05; done
exit "${EXIT_WITH:-0}"
'''


IDLE = {"gpus": []}  # what the fake nvidia-smi reports


def _git(d, *a):
    subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True)


@pytest.fixture
def gws(ws_dir, monkeypatch):
    """A committed workspace with scripts/run.sh, gpu_limit 4, 4 idle GPUs (fake nvidia-smi answer)."""
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text().replace('role = "dev"', 'role = "dev"\ngpu_limit = 4', 1)
                   + '\n[queue]\nmax_jobs = 4\nretry_delay_s = 0\nmax_attempts = 1\n')
    (ws_dir / "scripts").mkdir(exist_ok=True)
    s = ws_dir / "scripts/run.sh"
    s.write_text(SCRIPT)
    s.chmod(0o755)
    (ws_dir / "scripts/plain.sh").write_text("exit 0\n")         # not executable: run with bash
    _git(ws_dir, "init", "-q")
    _git(ws_dir, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "add", "-A")
    _git(ws_dir, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init")
    IDLE["gpus"] = [0, 1, 2, 3]
    monkeypatch.setattr(serving, "nvidia_idle_gpus", lambda: list(IDLE["gpus"]))
    return ws_dir


def _ws():
    return config.load()


def _jobs():
    return jobqueue.Store(_ws()).read()["jobs"]


def _events(name=None, job=None):
    return [e for e in jobqueue.Store(_ws()).events() if (name is None or e["event"] == name)
            and (job is None or e.get("job") == job)]


def _runs(d):
    p = d / "storage/script-runs"
    return [json.loads(f.read_text()) for f in sorted(p.glob("*.json"))] if p.is_dir() else []


def _daemon():
    return jobqueue.Daemon(_ws(), poll=0.05, log=lambda *_: None)


def _until(cond, timeout=30):
    t0 = time.time()
    while not cond():
        assert time.time() - t0 < timeout, "timed out"
        time.sleep(0.05)


def test_add_refuses_untracked_modified_and_outside_scripts(gws):
    ws = _ws()
    (gws / "scripts/new.sh").write_text("exit 0\n")
    with pytest.raises(ConfigError, match="not tracked by git"):
        jobqueue.add_script(ws, "scripts/new.sh", [])
    (gws / "scripts/run.sh").write_text(SCRIPT + "\n# edited\n")
    with pytest.raises(ConfigError, match="uncommitted changes"):
        jobqueue.add_script(ws, "scripts/run.sh", [])
    _git(gws, "checkout", "--", "scripts/run.sh")
    with pytest.raises(ConfigError, match="not inside the workspace"):
        jobqueue.add_script(ws, "../elsewhere.sh", [])
    with pytest.raises(ConfigError, match="no such file"):
        jobqueue.add_script(ws, "scripts/missing.sh", [])
    with pytest.raises(ConfigError, match="single-line"):
        jobqueue.add_script(ws, "scripts/run.sh", ["a\nb"])
    with pytest.raises(ConfigError, match="gpu_limit"):
        jobqueue.add_script(ws, "scripts/run.sh", [], gpus=5)
    assert _jobs() == {}


def test_add_records_script_commit_blob_and_args(gws):
    ws = _ws()
    jid, msg = jobqueue.add_script(ws, "scripts/run.sh", ["--lr", "1e-4"], gpus=2, note="sft")
    head = subprocess.run(["git", "-C", str(gws), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    j = _jobs()[jid]
    assert (j["kind"], j["script"], j["args"], j["commit"], j["gpus"]) == ("script", "scripts/run.sh", ["--lr", "1e-4"], head, 2)
    assert len(j["blob"]) == 40 and head[:10] in msg
    ev = _events("added", jid)[0]
    assert (ev["script"], ev["args"], ev["commit"], ev["blob"]) == ("scripts/run.sh", ["--lr", "1e-4"], head, j["blob"])
    assert jobqueue.add_script(ws, "scripts/run.sh", ["--lr", "1e-4"])[0] == "-"    # same command already queued
    assert jobqueue.add_script(ws, "scripts/run.sh", ["--lr", "2e-4"])[0] != "-"


def test_script_runs_with_its_gpus_and_args_verbatim(gws):
    weird = ["$(touch pwned)", "a b", ";", "*", "'q'"]
    jobqueue.add_script(_ws(), "scripts/run.sh", weird, gpus=2)
    jobqueue.add_script(_ws(), "scripts/plain.sh", [])
    _daemon().run(exit_when_empty=True)
    js = _jobs()
    assert [j["state"] for j in js.values()] == ["done", "done"], js
    assert js["j1"]["result"] == {"rc": 0}
    (r,) = _runs(gws)
    assert r["args"] == weird and not (gws / "pwned").exists()   # no shell anywhere
    assert r["cuda"] == "0,1" and r["job"] == "j1" and r["cwd"] == str(gws.resolve())
    st = _events("started", "j1")[0]
    assert (st["script"], st["args"], st["devices"]) == ("scripts/run.sh", weird, ["0", "1"]) and st["commit"]
    log = jobqueue.Store(_ws()).log_path("j1").read_text()
    assert "CUDA_VISIBLE_DEVICES=0,1 scripts/run.sh" in log
    assert "script scripts/run.sh" in jobqueue.ls(_ws()) and "exit 0" in jobqueue.ls(_ws())
    assert "args      " in jobqueue.show(_ws(), "j1")


def test_gpu_jobs_wait_for_gpus_within_the_limit(gws):
    (gws / "block").write_text("")
    ws = _ws()
    jobqueue.add_script(ws, "scripts/run.sh", ["first"], gpus=3)
    jobqueue.add_script(ws, "scripts/run.sh", ["second"], gpus=2)      # 3 + 2 > gpu_limit 4: waits
    jobqueue.add_script(ws, "scripts/run.sh", ["cpu"], gpus=0)         # fits: starts, sees no GPU
    d = _daemon()
    t = __import__("threading").Thread(target=d.run, kwargs={"exit_when_empty": True})
    t.start()
    try:
        _until(lambda: len(_runs(gws)) == 2)
        js = _jobs()
        assert (js["j1"]["state"], js["j2"]["state"], js["j3"]["state"]) == ("running", "queued", "running")
        assert {r["args"][0]: r["cuda"] for r in _runs(gws)} == {"first": "0,1,2", "cpu": ""}
        IDLE["gpus"] = [1, 2, 3]                                   # GPU 0 is busy with someone else's process
    finally:
        (gws / "block").unlink()
    t.join(30)
    cuda = {r["args"][0]: r["cuda"] for r in _runs(gws)}
    assert cuda["second"] in ("1,2", "2,3", "1,3") and "0" not in cuda["second"]
    assert all(j["state"] == "done" for j in _jobs().values())


def test_exit_code_fails_and_requeue_reruns_the_same_command(gws, monkeypatch):
    monkeypatch.setenv("EXIT_WITH", "7")
    jobqueue.add_script(_ws(), "scripts/run.sh", ["--resume"], gpus=1)
    _daemon().run(exit_when_empty=True)
    j = _jobs()["j1"]
    assert j["state"] == "failed" and j["error"].startswith("script exited 7"), j
    monkeypatch.setenv("EXIT_WITH", "0")
    assert "re-runs script scripts/run.sh --resume" in jobqueue.requeue(_ws(), "j1")
    _daemon().run(exit_when_empty=True)
    assert _jobs()["j1"]["state"] == "done"
    assert [r["args"] for r in _runs(gws)] == [["--resume"], ["--resume"]]


def test_cancel_stops_only_the_script(gws):
    (gws / "block").write_text("")
    jobqueue.add_script(_ws(), "scripts/run.sh", ["long"], gpus=1)
    d = _daemon()
    t = __import__("threading").Thread(target=d.run, kwargs={"exit_when_empty": True})
    t.start()
    _until(lambda: _jobs()["j1"]["state"] == "running" and _runs(gws))
    assert "SIGTERM" in jobqueue.cancel(_ws(), "j1")
    t.join(30)
    assert _jobs()["j1"]["state"] == "cancelled"
    (gws / "block").unlink()


def test_script_changed_after_add_is_refused_at_launch(gws):
    jobqueue.add_script(_ws(), "scripts/run.sh", [])
    (gws / "scripts/run.sh").write_text(SCRIPT + "\n# v2\n")
    _daemon().run(exit_when_empty=True)
    j = _jobs()["j1"]
    assert j["state"] == "failed" and "uncommitted changes" in j["error"]
    _git(gws, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qam", "v2")
    jobqueue.requeue(_ws(), "j1")
    _daemon().run(exit_when_empty=True)
    j = _jobs()["j1"]
    assert j["state"] == "failed" and "changed since it was queued" in j["error"] and _runs(gws) == []


def test_unknown_idle_gpus_make_gpu_scripts_wait(gws, monkeypatch):
    monkeypatch.setattr(serving, "nvidia_idle_gpus", lambda: None)
    jobqueue.add_script(_ws(), "scripts/run.sh", [], gpus=1)
    d = _daemon()
    d._claim()
    for _ in range(3):
        d.step()
    assert _jobs()["j1"]["state"] == "queued"


def test_cli_add_script(gws, capsys):
    assert cli.main(["queue", "add", "--script", "scripts/run.sh", "--gpus", "1", "--", "--lr", "1e-4", "x"]) == 0
    assert "added j1" in capsys.readouterr().out
    assert _jobs()["j1"]["args"] == ["--lr", "1e-4", "x"]
    assert cli.main(["queue", "add", "--script", "scripts/run.sh", "-b", "toy"]) == 2
    assert cli.main(["queue", "add", "-b", "toy", "-m", "mock-a", "--", "stray"]) == 2


SERVICE_BACKEND = '''
from vexp import register_serving
from vexp.registry import SERVING
SERVING.pop("hold", None)


class Hold:
    def __init__(self, ws):
        pass
    def idle_gpus(self):
        return [0, 1, 2, 3]
    def up(self, group, gpus):
        pass
    def ready(self, group):
        return {"base_url": "http://fake"}
    def down(self, group):
        pass


@register_serving("hold")
def make(ws):
    return Hold(ws)
'''


def test_script_gpus_never_overlap_a_service(gws):
    cfg = gws / "vexp.toml"
    cfg.write_text(cfg.read_text().replace('mode = "record"', 'mode = "off"').replace("[queue]\n", '[queue]\nserving = "hold"\n'))
    (gws / "plugins").mkdir(exist_ok=True)
    (gws / "plugins/hold.py").write_text(SERVICE_BACKEND)
    (gws / "models/srv.toml").write_text('kind = "mock"\n[serve]\nweights = "/abs/path/w"\n')
    cli.main(["freeze", "toy"])
    (gws / "block").write_text("")
    jobqueue.add_script(_ws(), "scripts/run.sh", ["train"], gpus=2, priority=1)
    cli.main(["queue", "add", "-b", "toy", "-m", "srv", "-s", "smoke"])
    d = _daemon()
    t = __import__("threading").Thread(target=d.run, kwargs={"exit_when_empty": True})
    t.start()
    try:
        _until(lambda: _runs(gws) and d.services)
        svc_gpus = {g for v in d.services.values() for g in v["gpus"]}
        train = set(map(int, _runs(gws)[0]["cuda"].split(",")))
        assert len(train) == 2 and not train & svc_gpus and len(svc_gpus) <= 2   # gpu_limit 4 in all
    finally:
        (gws / "block").unlink()
    t.join(30)
    assert all(j["state"] == "done" for j in _jobs().values()), _jobs()
