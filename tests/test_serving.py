"""Serving groups: group key from [serve] only, service lifecycle in the queue daemon, GPU split across
groups within gpu_limit and idle GPUs, and the per-group in-flight request budget."""
import json
import threading
import time
from pathlib import Path

import pytest

from vexp import cli, config, jobqueue, models, serving
from vexp.config import ConfigError

FAKE_BACKEND = '''
import json
from vexp import register_serving
from vexp.registry import SERVING

SERVING.pop("fake", None)  # each test workspace loads its own copy


class Fake:
    """GPUs come from <storage>/idle.json; a service holds its GPUs until down; ready on the 2nd poll."""
    def __init__(self, ws):
        self.root = ws.storage
        self.polls = {}

    def _used(self, new=None):
        p = self.root / "used.json"
        if new is not None:
            p.write_text(json.dumps(new))
        return json.loads(p.read_text()) if p.exists() else []

    def _log(self, **kw):
        with open(self.root / "serving.jsonl", "a") as f:
            f.write(json.dumps(kw) + "\\n")

    def idle_gpus(self):
        return [g for g in json.loads((self.root / "idle.json").read_text()) if g not in self._used()]

    def up(self, group, gpus):
        if group["serve"].get("broken"):
            raise RuntimeError("cannot load weights")
        assert not set(gpus) & set(self._used()), "up on a GPU that is in use"
        self._used(self._used() + list(gpus))
        self._log(op="up", key=group["key"], model=group["model"], gpus=list(gpus))

    def ready(self, group):
        self.polls[group["key"]] = self.polls.get(group["key"], 0) + 1
        return {"base_url": "http://fake/" + group["key"]} if self.polls[group["key"]] >= 2 else None

    def down(self, group):
        self._used([g for g in self._used() if g not in group["gpus"]])
        self._log(op="down", key=group["key"], model=group["model"], gpus=list(group["gpus"]))


@register_serving("fake")
def make(ws):
    return Fake(ws)
'''

PROBE_MODEL = '''
import os, threading, time
from pathlib import Path
from vexp import register_model_kind
from vexp.registry import MODEL_KINDS

MODEL_KINDS.pop("probe", None)


@register_model_kind("probe")
def _probe(spec):
    """Records the endpoint it was given and how many calls are in flight across processes."""
    obs = Path(spec["obs_dir"])
    obs.mkdir(parents=True, exist_ok=True)
    def call(prompt, extra):
        with open(obs / "endpoints.txt", "a") as f:
            f.write(spec["name"] + " " + os.environ.get("VEXP_SERVE_ENDPOINTS", "") + "\\n")
        me = obs / f"inflight-{os.getpid()}-{threading.get_ident()}-{time.time_ns()}"
        me.write_text("")
        n = sum(1 for p in obs.iterdir() if p.name.startswith("inflight-"))
        with open(obs / "max.txt", "a") as f:
            f.write(f"{n}\\n")
        time.sleep(float(spec.get("delay", 0.01)))
        me.unlink()
        return {"text": "Answer: A"}
    return call
'''


def _ws():
    return config.load()


def _jobs():
    return jobqueue.Store(_ws()).read()["jobs"]


def _events(name=None):
    evs = jobqueue.Store(_ws()).events()
    return [e for e in evs if name is None or e["event"] == name]


def _backend_log(st):
    p = st / "serving.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def _until(cond, timeout=30):
    t0 = time.time()
    while not cond():
        assert time.time() - t0 < timeout, "timed out"
        time.sleep(0.05)


@pytest.fixture
def sws(ws_dir):
    """Workspace with the fake serving backend, a probe model kind and 4 idle GPUs (gpu_limit 4)."""
    st = ws_dir / "storage"
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text().replace('mode = "record"', 'mode = "off"')
                   .replace('role = "dev"', 'role = "dev"\ngpu_limit = 4', 1)
                   + '\n[queue]\nserving = "fake"\nmax_jobs = 4\nper_gpu_concurrency = 2\nretry_delay_s = 0\n')
    (ws_dir / "plugins").mkdir(exist_ok=True)
    (ws_dir / "plugins/fake_serving.py").write_text(FAKE_BACKEND)
    (ws_dir / "plugins/probe.py").write_text(PROBE_MODEL)
    (st / "idle.json").write_text("[0, 1, 2, 3]")
    cli.main(["freeze", "toy"])
    return ws_dir


def _model(ws_dir, name, delay=0.01, extra="", **serve):
    serve = {"weights": "/abs/path/w", **serve}
    body = "\n".join(f"{k} = {json.dumps(v)}" for k, v in serve.items())
    (ws_dir / f"models/{name}.toml").write_text(
        f'kind = "probe"\nmodel = "same-name"\nobs_dir = "{ws_dir / "storage/obs"}"\ndelay = {delay}\n{extra}\n[serve]\n{body}\n')


def _daemon():
    return jobqueue.Daemon(_ws(), poll=0.05, log=lambda *_: None)


# ------------------------------------------------------------------ group key

def test_group_key_is_the_serve_settings_not_the_name(sws):
    _model(sws, "a", max_pixels=1003520)
    _model(sws, "b", max_pixels=200704)                          # same request name, other image setting
    _model(sws, "c", extra="temperature = 0.7", max_pixels=1003520)   # generation setting only
    (sws / "models/d.toml").write_text('like = "a"\n[serve]\nmax_pixels = 200704\n')
    ws = _ws()
    g = {m: serving.group_of(models.load_spec(ws, m))["key"] for m in "abcd"}
    assert g["a"] != g["b"]                                      # two services
    assert g["a"] == g["c"]                                      # shares a's service
    assert g["d"] == g["b"]                                      # `like` overrides one server setting
    assert models.load_spec(ws, "d")["serve"]["weights"] == "/abs/path/w"
    ids = {m: models.load_spec(ws, m)["_identity"] for m in "ab"}
    assert ids["a"] != ids["b"]                                  # server settings change outputs
    assert serving.group_of(models.load_spec(ws, "mock-a")) is None
    (sws / "models/e.toml").write_text('kind = "probe"\nmodel = "x"\nobs_dir = "/abs/path"\n[serve]\ndtype = "bf16"\n')
    with pytest.raises(ConfigError, match="weights"):
        serving.group_of(models.load_spec(ws, "e"))
    assert cli.main(["queue", "add", "-b", "toy", "-m", "e", "-s", "smoke"]) == 2


def test_models_without_serve_keep_their_identity(ws_dir):
    from vexp.io import stable_hash
    spec = models.load_spec(config.load(), "mock-a")
    keys = ("kind", "model", "accuracy", "temperature", "top_p", "max_tokens", "seed", "system")
    assert spec["_identity"] == stable_hash({k: spec.get(k) for k in keys if k in spec})


def test_split_targets():
    t = serving.targets
    one = [{"key": "a", "priority": 0, "seq": 1}]
    two = one + [{"key": "b", "priority": 0, "seq": 2}]
    three = two + [{"key": "c", "priority": 5, "seq": 3}]
    assert t(one, 4) == {"a": 4}
    assert t(two, 4) == {"a": 2, "b": 2}
    assert t(three, 4) == {"c": 2, "a": 1, "b": 1}               # the remainder goes by priority
    assert t(three, 2) == {"c": 1, "a": 1, "b": 0}               # more groups than GPUs
    assert t(two, 0) == {"a": 0, "b": 0}


# ------------------------------------------------------------------ lifecycle

def test_two_groups_split_gpus_and_share_by_serve_key(sws):
    st = sws / "storage"
    _model(sws, "a", max_pixels=1003520)
    _model(sws, "b", max_pixels=200704)
    _model(sws, "c", extra="temperature = 0.7", max_pixels=1003520)
    cli.main(["queue", "add", "-b", "toy", "-m", "a,b,c", "-s", "smoke"])
    _daemon().run(exit_when_empty=True)
    assert all(j["state"] == "done" for j in _jobs().values()), _jobs()
    log = _backend_log(st)
    ups = [e for e in log if e["op"] == "up"]
    assert len(ups) == 2 and sorted(len(e["gpus"]) for e in ups) == [2, 2]
    assert sorted(g for e in ups for g in e["gpus"]) == [0, 1, 2, 3]
    assert sorted(e["key"] for e in log if e["op"] == "down") == sorted(e["key"] for e in ups)
    assert json.loads((st / "used.json").read_text()) == []      # every GPU given back
    js = _jobs()
    assert js["j1"]["service"] == js["j3"]["service"] != js["j2"]["service"]
    seen = (st / "obs/endpoints.txt").read_text()
    assert f'"a": "http://fake/{js["j1"]["service"]}"' in seen    # each job got its own service's endpoint
    assert f'"b": "http://fake/{js["j2"]["service"]}"' in seen


def test_one_group_gets_all_gpus_and_never_busy_ones(sws):
    st = sws / "storage"
    _model(sws, "a")
    (st / "idle.json").write_text("[1, 3, 5]")                   # 0 and 2 are someone else's
    cli.main(["queue", "add", "-b", "toy", "-m", "a", "-s", "smoke"])
    _daemon().run(exit_when_empty=True)
    ups = [e for e in _backend_log(st) if e["op"] == "up"]
    assert [e["gpus"] for e in ups] == [[1, 3, 5][:3]]           # all idle ones, within gpu_limit 4
    (st / "idle.json").write_text("[0, 1, 2, 3, 4, 5]")
    (st / "serving.jsonl").unlink()
    cli.main(["queue", "requeue", "j1"])
    _daemon().run(exit_when_empty=True)
    assert [len(e["gpus"]) for e in _backend_log(st) if e["op"] == "up"] == [4]   # gpu_limit caps it


def test_service_stops_when_its_group_has_no_work(sws):
    _model(sws, "a")
    _model(sws, "b", delay=0.1, max_pixels=1)
    cli.main(["queue", "add", "-b", "toy", "-m", "a", "-s", "smoke"])
    cli.main(["queue", "add", "-b", "toy", "-m", "b", "-s", "quick", "-j", "1"])
    _daemon().run(exit_when_empty=True)
    evs = _events()
    at = lambda pred: next(i for i, e in enumerate(evs) if pred(e))
    a_down = at(lambda e: e["event"] == "service_down" and e["model"] == "a")
    assert evs[a_down]["reason"] == "no queued or running job needs it"
    assert a_down < at(lambda e: e["event"] == "done" and e.get("job") == "j2")   # freed while b still ran


def test_rebalance_drains_a_service_for_a_new_group(sws):
    st = sws / "storage"
    _model(sws, "a", delay=0.05)
    _model(sws, "b", max_pixels=1)
    cfg = sws / "vexp.toml"
    cfg.write_text(cfg.read_text().replace("max_jobs = 4", "max_jobs = 1"))
    cli.main(["queue", "add", "-b", "toy", "-m", "a", "-s", "quick", "-j", "1"])          # j1: long, a alone
    cli.main(["queue", "add", "-b", "toy", "-m", "a", "-s", "smoke"])                      # j2: more work for a
    t = threading.Thread(target=_daemon().run, kwargs={"exit_when_empty": True})
    t.start()
    try:
        _until(lambda: _jobs()["j1"]["state"] == "running")
        assert [len(e["gpus"]) for e in _backend_log(st) if e["op"] == "up"] == [4]
        cli.main(["queue", "add", "-b", "toy", "-m", "b", "-s", "smoke"])                  # j3: b has no GPU
    finally:
        t.join(60)
    assert not t.is_alive()
    assert all(j["state"] == "done" for j in _jobs().values())
    drains = [e["reason"] for e in _events("service_draining")]
    assert drains[0] == "another group has no GPUs"               # a gives GPUs back after j1, no kill
    assert set(drains[1:]) <= {"restarts on 4 GPUs"}               # once b is done, a may grow again
    ups = [(e["model"], len(e["gpus"])) for e in _backend_log(st) if e["op"] == "up"]
    assert ups[0] == ("a", 4) and sorted(ups[1:3]) == [("a", 2), ("b", 2)]
    assert _jobs()["j2"]["started"] >= _jobs()["j1"]["finished"]  # j2 waited for the drain


def test_failed_service_fails_only_its_jobs(sws):
    _model(sws, "a")
    _model(sws, "bad", broken=True)
    cli.main(["queue", "add", "-b", "toy", "-m", "a,bad", "-s", "smoke"])
    _daemon().run(exit_when_empty=True)
    js = _jobs()
    assert js["j1"]["state"] == "done"
    assert js["j2"]["state"] == "failed" and "cannot load weights" in js["j2"]["error"]


def test_no_backend_means_no_services(ws_dir):
    cli.main(["freeze", "toy"])
    (ws_dir / "models/s.toml").write_text('kind = "mock"\nmodel = "s"\n[serve]\nweights = "/abs/path/w"\n')
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text().replace('mode = "record"', 'mode = "off"'))
    cli.main(["queue", "add", "-b", "toy", "-m", "s", "-s", "smoke"])
    jobqueue.Daemon(_ws(), poll=0.05, log=lambda *_: None).run(exit_when_empty=True)
    assert _jobs()["j1"]["state"] == "done" and "service" not in _jobs()["j1"]


def test_unregistered_backend_is_a_config_error(ws_dir):
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text() + '\n[queue]\nserving = "nope"\n')
    with pytest.raises(ConfigError, match="not registered"):
        jobqueue.Daemon(_ws())


# ------------------------------------------------------------------ in-flight budget

def test_inflight_budget_is_shared_by_the_groups_jobs(sws):
    st = sws / "storage"
    (st / "idle.json").write_text("[0]")                           # one GPU x 2 = 2 requests in flight
    _model(sws, "a", delay=0.03)
    _model(sws, "a2", delay=0.03, extra="temperature = 0.5")        # same service, other generation setting
    cli.main(["queue", "add", "-b", "toy", "-m", "a,a2", "-s", "quick"])
    _daemon().run(exit_when_empty=True)
    js = _jobs()
    assert js["j1"]["service"] == js["j2"]["service"] and all(j["state"] == "done" for j in js.values())
    peaks = [int(x) for x in (st / "obs/max.txt").read_text().split()]
    assert max(peaks) <= 2                                        # 2 jobs x 2 threads, never more than 2
    for j in js.values():                                          # alone, a job may use the whole budget
        assert json.loads((_ws().runs_dir / j["run_id"] / "run.json").read_text())["concurrency"] == 2


def test_explicit_j_caps_one_job(sws):
    (sws / "storage/idle.json").write_text("[0, 1]")
    _model(sws, "a")
    cli.main(["queue", "add", "-b", "toy", "-m", "a", "-s", "smoke", "-j", "1"])
    _daemon().run(exit_when_empty=True)
    rid = _jobs()["j1"]["run_id"]
    assert json.loads((_ws().runs_dir / rid / "run.json").read_text())["concurrency"] == 1
    svc_up = _events("service_up")[0]
    assert len(svc_up["gpus"]) == 2


def test_slots_bound_concurrency(tmp_path):
    s = serving.Slots(tmp_path / "slots", 2)
    live, peak, lock = [0], [0], threading.Lock()

    def work():
        with s.take():
            with lock:
                live[0] += 1
                peak[0] = max(peak[0], live[0])
            time.sleep(0.05)
            with lock:
                live[0] -= 1

    ts = [threading.Thread(target=work) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert peak[0] == 2


def test_openai_kind_uses_the_daemons_endpoint(monkeypatch):
    seen = []

    class R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": "A"}}]}).encode()

    monkeypatch.setattr(models.urllib.request, "urlopen", lambda req, timeout: seen.append(req.full_url) or R())
    monkeypatch.setenv(serving.ENDPOINTS_ENV, json.dumps({"m": "http://svc:9/v1"}))
    models._openai({"name": "m", "model": "x", "base_url": "http://cfg/v1"})("hi", {})
    models._openai({"name": "judge", "model": "x", "base_url": "http://cfg/v1"})("hi", {})
    assert seen == ["http://svc:9/v1/chat/completions", "http://cfg/v1/chat/completions"]


def test_ls_shows_services(sws, capsys):
    _model(sws, "a")
    cli.main(["queue", "add", "-b", "toy", "-m", "a", "-s", "smoke"])
    d = _daemon()
    d._claim()
    try:
        for _ in range(3):
            d.step()
        capsys.readouterr()
        cli.main(["queue", "ls"])
        out = capsys.readouterr().out
        assert "| service | model | GPUs |" in out and "| a | 0,1,2,3 |" in out
    finally:
        for jid in list(d.children):
            d._kill(jid)
        for k in list(d.services):
            d._down(k, "test end")
    assert Path(sws / "storage/used.json").read_text() == "[]"


def test_split_targets_keep_incumbents_at_equal_priority():
    t = serving.targets
    g = lambda k, p, seq, inc=False: {"key": k, "priority": p, "seq": seq, "incumbent": inc}
    # 3 groups, 2 GPUs: the two holding services keep them though a newer seq would sort first
    assert t([g("new", 0, 1), g("a", 0, 5, True), g("b", 0, 9, True)], 2) == {"a": 1, "b": 1, "new": 0}
    # a higher priority still wins over an incumbent
    assert t([g("hi", 3, 9), g("a", 0, 1, True), g("b", 0, 2, True)], 2) == {"hi": 1, "a": 1, "b": 0}


def test_equal_priority_groups_do_not_take_turns(sws):
    """More groups than GPUs, all priority 0: services finish their groups' work instead of draining in
    turns each time the order of first queued jobs changes."""
    st = sws / "storage"
    (st / "idle.json").write_text("[0, 1]")
    for m, px in (("a", 1), ("b", 2), ("c", 3)):
        _model(sws, m, delay=0.01, max_pixels=px)
    cli.main(["queue", "add", "-b", "toy", "-m", "a,b,c", "-s", "quick"])
    cli.main(["queue", "add", "-b", "toy", "-m", "a,b,c", "-s", "smoke"])
    _daemon().run(exit_when_empty=True)
    assert all(j["state"] == "done" for j in _jobs().values())
    ups = [e["model"] for e in _backend_log(st) if e["op"] == "up"]
    drains = [e["reason"] for e in _events("service_draining")]
    assert set(drains) <= {"restarts on 2 GPUs"}, drains          # growing once the others are done is fine
    assert len(ups) == 3 + len(drains), ups                       # otherwise each model is served once



def test_job_slots_are_shared_by_ready_services(sws):
    """A high-priority group does not hold every job slot while another loaded model has work."""
    _model(sws, "a", max_pixels=1)
    _model(sws, "b", max_pixels=2)
    cli.main(["queue", "add", "-b", "toy", "-m", "a", "-s", "smoke,quick", "--priority", "5"])
    cli.main(["queue", "add", "-b", "toy", "-m", "b", "-s", "smoke,quick"])
    d = _daemon()
    st = d.store.read()
    ka, kb = (d._group(j)["key"] for j in (st["jobs"]["j1"], st["jobs"]["j3"]))
    assert ka != kb
    d.services = {k: {"state": "ready", "gpus": [i]} for i, k in enumerate((ka, kb))}
    d.cfg["max_jobs"] = 2
    picked = d._pick(st)
    assert sorted(d._group(st["jobs"][j])["key"] for j in picked) == sorted([ka, kb])   # one each, not both a
