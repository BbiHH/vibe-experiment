"""Built-in `vllm` serving backend: [serve] -> vllm flags, site [sites.X.vllm] settings, replicas in tmux on
127.0.0.1 with free ports, readiness from /v1/models, round robin over replicas, down stops only its own
sessions. No GPU, no vllm, no tmux: fake executables on PATH."""
import json
import random
import sys
import time

import pytest

from vexp import cli, config, jobqueue, models, serving, vllm_serving
from vexp.config import ConfigError
from vexp.registry import register_serving

FAKE_TMUX = '''#!{py}
"""tmux new-session -d -s NAME CMD | has-session -t NAME | kill-session -t NAME, with processes."""
import os, signal, subprocess, sys
d = os.environ["FAKE_TMUX_DIR"]
os.makedirs(d, exist_ok=True)
a = sys.argv[1:]
def pid(name):
    p = os.path.join(d, name)
    return int(open(p).read()) if os.path.exists(p) else None
def alive(n):
    try:
        os.kill(n, 0)
    except OSError:
        return False
    try:  # a zombie is not alive
        return os.waitpid(n, os.WNOHANG) == (0, 0)
    except ChildProcessError:
        return True
if a[0] == "new-session":
    name = a[a.index("-s") + 1]
    p = subprocess.Popen(["bash", "-c", a[-1]], start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    open(os.path.join(d, name), "w").write(str(p.pid))
    with open(os.path.join(d, "commands.log"), "a") as f:
        f.write(a[-1] + "\\n")
elif a[0] == "has-session":
    n = pid(a[a.index("-t") + 1])
    sys.exit(0 if n and alive(n) else 1)
elif a[0] == "kill-session":
    name = a[a.index("-t") + 1]
    n = pid(name)
    if n:
        try:
            os.killpg(n, signal.SIGTERM)
        except OSError:
            pass
        os.unlink(os.path.join(d, name))
'''

FAKE_VLLM = '''#!{py}
"""vllm --version | vllm serve WEIGHTS --served-model-name N ... --host H --port P: an OpenAI-style stub."""
import json, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
a = sys.argv[1:]
if a == ["--version"]:
    print("0.0.fake")
    sys.exit(0)
assert a[0] == "serve", a
name, host, port = (a[a.index(k) + 1] for k in ("--served-model-name", "--host", "--port"))
out = os.environ["FAKE_VLLM_OUT"]
os.makedirs(out, exist_ok=True)
json.dump({{"argv": a, "cuda": os.environ.get("CUDA_VISIBLE_DEVICES"), "cpath": os.environ.get("CPATH")}},
          open(os.path.join(out, port + ".json"), "w"))
if "broken" in a[1]:
    print("RuntimeError: CUDA out of memory", flush=True)
    sys.exit(1)

class H(BaseHTTPRequestHandler):
    def log_message(self, *x):
        pass
    def _send(self, d):
        b = json.dumps(d).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)
    def do_GET(self):
        self._send({{"data": [{{"id": name}}]}})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["model"] == name, body
        with open(os.path.join(out, port + ".requests"), "a") as f:
            f.write("x\\n")
        self._send({{"choices": [{{"message": {{"content": "Answer: A"}}, "finish_reason": "stop"}}], "usage": {{}}}})

ThreadingHTTPServer((host, int(port)), H).serve_forever()
'''


@pytest.fixture
def vws(ws_dir, tmp_path, monkeypatch):
    """Workspace with [queue] serving = "vllm", fake tmux on PATH, fake vllm as the site's executable,
    gpu_limit 2, two idle GPUs."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, text in (("tmux", FAKE_TMUX), ("vllm", FAKE_VLLM)):
        (bin_ / name).write_text(text.format(py=sys.executable))
        (bin_ / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{__import__('os').environ['PATH']}")
    monkeypatch.setenv("FAKE_TMUX_DIR", str(tmp_path / "tmux"))
    monkeypatch.setenv("FAKE_VLLM_OUT", str(tmp_path / "vllm-out"))
    site = config.load().site.name
    port = random.randint(20000, 40000)
    cfg = ws_dir / "vexp.toml"
    cfg.write_text(cfg.read_text().replace('mode = "record"', 'mode = "off"')
                   .replace('role = "dev"', 'role = "dev"\ngpu_limit = 2', 1)
                   + '\n[queue]\nserving = "vllm"\nmax_jobs = 2\nretry_delay_s = 0\nmax_attempts = 1\n'
                   + f'serve_timeout_s = 60\n\n[sites.{site}.vllm]\nexecutable = "{bin_ / "vllm"}"\n'
                   + f'env = {{CPATH = "/abs/path/include"}}\nport_start = {port}\n')
    monkeypatch.setattr(vllm_serving.VllmServing, "idle_gpus", lambda self: [0, 1])
    cli.main(["freeze", "toy"])
    ws_dir.joinpath("templates").mkdir()
    ws_dir.joinpath("templates/chat.jinja").write_text("{{ messages }}")
    return tmp_path


def _model(ws_dir, name, weights="/abs/path/w", extra=""):
    (ws_dir / f"models/{name}.toml").write_text(
        f'kind = "openai"\nmodel = "served-x"\nbase_url = "http://127.0.0.1:9/v1"\ntimeout_s = 10\n'
        f'[serve]\nweights = "{weights}"\ndtype = "bfloat16"\nmax_model_len = 4096\n'
        f'limit_mm_per_prompt = {{image = 2}}\nenforce_eager = true\nchat_template = "templates/chat.jinja"\n'
        f'args = ["--max-num-seqs", "8"]\n{extra}')


def _ws():
    return config.load()


def _jobs():
    return jobqueue.Store(_ws()).read()["jobs"]


def _daemon():
    return jobqueue.Daemon(_ws(), poll=0.05, log=lambda *_: None)


def _group(name):
    return serving.group_of(models.load_spec(_ws(), name))


def test_serve_table_becomes_vllm_flags(ws_dir):
    _model(ws_dir, "srv", weights="weights/qwen")
    (ws_dir / "storage/weights/qwen").mkdir(parents=True)
    args = vllm_serving.serve_args(_ws(), _group("srv"))
    assert args[:4] == ["serve", str(_ws().storage / "weights/qwen"), "--served-model-name", "served-x"]
    pairs = dict(zip(args[4::1], args[5::1]))
    assert pairs["--dtype"] == "bfloat16" and pairs["--max-model-len"] == "4096"
    assert json.loads(pairs["--limit-mm-per-prompt"]) == {"image": 2}
    assert pairs["--chat-template"] == str(ws_dir / "templates/chat.jinja")
    assert "--enforce-eager" in args and args[-2:] == ["--max-num-seqs", "8"]
    _model(ws_dir, "hub", weights="Org/Model-7B")
    assert vllm_serving.serve_args(_ws(), _group("hub"))[1] == "Org/Model-7B"     # not on disk: a Hub id


def test_unknown_serve_key_is_refused_with_the_mapped_list(ws_dir):
    _model(ws_dir, "srv", extra="max_pixels = 1003520\n")
    with pytest.raises(vllm_serving.ServeError, match=r"\['max_pixels'\].*args = \[\.\.\.\]"):
        vllm_serving.serve_args(_ws(), _group("srv"))


def test_site_settings_are_checked(ws_dir):
    site = config.load().site.name
    cfg = ws_dir / "vexp.toml"
    base = cfg.read_text()
    cfg.write_text(base + f'\n[sites.{site}.vllm]\nexecutable = "/abs/path/vllm"\npython = "/abs/path/python"\n')
    with pytest.raises(ConfigError, match="not both"):
        vllm_serving.VllmServing(_ws())
    cfg.write_text(base + f'\n[sites.{site}.vllm]\nexe = "/abs/path/vllm"\n')
    with pytest.raises(ConfigError, match="unknown key"):
        vllm_serving.VllmServing(_ws())
    cfg.write_text(base + f'\n[sites.{site}.vllm]\npython = "/abs/path/python"\n')
    assert vllm_serving.VllmServing(_ws()).site["prefix"] == ["/abs/path/python", "-m", "vllm.entrypoints.cli.main"]
    cfg.write_text(base)
    assert vllm_serving.VllmServing(_ws()).site["prefix"] == ["vllm"]                # default: vllm on PATH


def test_a_plugin_cannot_take_the_builtin_name():
    with pytest.raises(ValueError, match="built into vexp"):
        register_serving("vllm")(lambda ws: None)


def test_queue_serves_two_replicas_end_to_end(ws_dir, vws):
    _model(ws_dir, "srv")
    assert cli.main(["queue", "add", "-b", "toy", "-m", "srv", "-s", "smoke"]) == 0
    _daemon().run(exit_when_empty=True)
    j = _jobs()["j1"]
    assert j["state"] == "done", j
    outs = {p.stem: json.loads(p.read_text()) for p in (vws / "vllm-out").glob("*.json")}
    assert sorted(o["cuda"] for o in outs.values()) == ["0", "1"]                # one replica per GPU
    for port, o in outs.items():
        a = o["argv"]
        assert a[a.index("--host") + 1] == "127.0.0.1" and a[a.index("--port") + 1] == port
        assert o["cpath"] == "/abs/path/include"
    reqs = {p.stem: len(p.read_text().split()) for p in (vws / "vllm-out").glob("*.requests")}
    assert len(reqs) == 2 and sum(reqs.values()) == 4                           # round robin over replicas
    ws = _ws()
    assert not list(ws.storage_path("serve").glob("*.json"))                    # down: nothing recorded left
    assert not [p for p in (vws / "tmux").iterdir() if p.name.startswith("vexp-serve-")]
    for port in outs:
        assert not vllm_serving.port_open(int(port))
    logs = list(ws.storage_path("logs").glob("serve-srv-*-r*.log"))
    assert len(logs) == 2 and "== vexp serve gpus" in logs[0].read_text()


def test_tensor_parallel_replicas(ws_dir, vws):
    _model(ws_dir, "srv", extra="tensor_parallel_size = 2\n")
    b = vllm_serving.VllmServing(_ws())
    g = {**_group("srv"), "gpus": [0, 1, 2]}
    with pytest.raises(vllm_serving.ServeError, match="needs 2 GPUs per replica"):
        b.up(g, [0])
    b.up(g, [0, 1, 2])
    try:
        reps = b._replicas(g["key"])
        assert [r["gpus"] for r in reps] == ["0,1"]
        t0 = time.time()
        while b.ready(g) is None:
            assert time.time() - t0 < 30
            time.sleep(0.1)
        info = b.ready(g)
        assert info["base_urls"] == [reps[0]["url"]] and info["base_url"].startswith("http://127.0.0.1:")
    finally:
        b.down(g)
    assert b._replicas(g["key"]) == []


def test_vllm_version_pin(ws_dir, vws):
    _model(ws_dir, "srv", extra='vllm_version = "0.11.0"\n')
    b = vllm_serving.VllmServing(_ws())
    with pytest.raises(vllm_serving.ServeError, match="gives '0.0.fake'"):
        b.up({**_group("srv"), "gpus": [0]}, [0])


def test_engine_that_dies_fails_its_jobs_with_the_log_line(ws_dir, vws):
    _model(ws_dir, "srv", weights="/abs/path/broken")
    cli.main(["queue", "add", "-b", "toy", "-m", "srv", "-s", "smoke"])
    _daemon().run(exit_when_empty=True)
    j = _jobs()["j1"]
    assert j["state"] == "failed" and "CUDA out of memory" in j["error"], j


def test_down_stops_only_its_own_sessions(ws_dir, vws):
    import subprocess
    subprocess.run(["tmux", "new-session", "-d", "-s", "someone-else", "sleep 30"])
    _model(ws_dir, "srv")
    b = vllm_serving.VllmServing(_ws())
    g = {**_group("srv"), "gpus": [0]}
    b.up(g, [0])
    b.down(g)
    assert vllm_serving.tmux_alive("someone-else")
    subprocess.run(["tmux", "kill-session", "-t", "someone-else"])
