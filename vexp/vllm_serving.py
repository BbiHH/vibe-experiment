"""Built-in serving backend `vllm` for the job queue: `[queue] serving = "vllm"`.

Ported from the binbench workspace (repo binbench, `plugins/binbench.py` class `BinbenchServing` and
`minibench/serving.py`, commit 18c6af8), keeping only what is generic: tmux sessions per replica, a
free port per replica on 127.0.0.1, readiness from `/v1/models` listing the served name, `down`
stopping only the sessions this backend recorded, and idle GPUs = little memory used and no compute
process. Dropped: binbench's own GPU budget (the queue's `gpu_limit` does that), its model config
format, asset resolution and environment names.

What is served comes only from the model spec's `[serve]` table (see serving.py):

    [serve]
    weights = "/abs/path/Qwen2.5-VL-7B"      # required; relative = under the site's storage or shared root,
                                             # else passed as is (a Hub id)
    dtype = "bfloat16"
    max_model_len = 32768
    gpu_memory_utilization = 0.9
    limit_mm_per_prompt = {image = 4}        # tables become JSON
    chat_template = "templates/chat.jinja"   # relative = in the workspace
    tensor_parallel_size = 1                 # GPUs per replica (default 1)
    args = ["--max-num-seqs", "64"]          # anything else, passed through verbatim (no shell)

Every other key is refused (put it in `args`), so nothing in `[serve]` is silently ignored.

How the server is started comes only from site config, so no path is in a model spec:

    [sites.gpu.vllm]
    executable = "/abs/path/env/bin/vllm"    # default: `vllm` on PATH; or python = ".../bin/python"
    env = {CPATH = "/abs/path/include", HF_HOME = "/abs/path/hf"}
    port_start = 8000                        # first port tried (default 8000)
    idle_mib = 1024                          # a GPU with less memory used and no process is idle

Replicas: a service given G GPUs runs G // tensor_parallel_size replicas, each `vllm serve` on its own
GPUs, port and tmux session `vexp-serve-<storage tag>-<group key>-r<k>`, log
`<storage>/logs/serve-<model>-<key>-r<k>.log`. Jobs get every replica's URL and send requests round
robin (`kind = "openai"`). The replicas this backend started are listed in `<storage>/serve/<key>.json`;
`down` kills exactly those sessions.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

from .config import ConfigError
from .io import stable_hash, write_json
from .registry import register_builtin_serving

ARG_KEYS = {  # [serve] key -> vllm flag (value passed as the next argument; tables / arrays as JSON)
    "dtype": "--dtype",
    "max_model_len": "--max-model-len",
    "gpu_memory_utilization": "--gpu-memory-utilization",
    "limit_mm_per_prompt": "--limit-mm-per-prompt",
    "mm_processor_kwargs": "--mm-processor-kwargs",
    "chat_template": "--chat-template",
    "tensor_parallel_size": "--tensor-parallel-size",
    "max_num_seqs": "--max-num-seqs",
    "max_num_batched_tokens": "--max-num-batched-tokens",
    "revision": "--revision",
    "tokenizer": "--tokenizer",
    "quantization": "--quantization",
    "kv_cache_dtype": "--kv-cache-dtype",
    "seed": "--seed",
    "generation_config": "--generation-config",
}
FLAG_KEYS = {  # [serve] key = true adds the flag; false leaves it out (vLLM's default)
    "trust_remote_code": "--trust-remote-code",
    "enforce_eager": "--enforce-eager",
    "enable_prefix_caching": "--enable-prefix-caching",
}
OWN_KEYS = ("weights", "served_model_name", "args", "vllm_version")  # read by this backend itself
SITE_KEYS = ("executable", "python", "env", "port_start", "idle_mib")


class ServeError(RuntimeError):
    pass


def _sh(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def endpoint_ready(base_url: str, served: str | None) -> bool:
    """The endpoint answers /models and lists `served` (a port another server holds does not count)."""
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/models", timeout=3) as r:
            if r.status != 200:
                return False
            ids = {m.get("id") for m in json.loads(r.read() or b"{}").get("data", [])}
            return served is None or served in ids
    except Exception:
        return False


def tmux_alive(name: str) -> bool:
    try:
        return _sh(["tmux", "has-session", "-t", name]).returncode == 0
    except FileNotFoundError:
        return False


def idle_gpus(idle_mib: int = 1024) -> list[int] | None:
    """GPU indices with less than `idle_mib` MiB used and no compute process; None without nvidia-smi."""
    try:
        q = _sh(["nvidia-smi", "--query-gpu=index,memory.used,uuid", "--format=csv,noheader,nounits"], timeout=30)
        a = _sh(["nvidia-smi", "--query-compute-apps=gpu_uuid", "--format=csv,noheader"], timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if q.returncode or a.returncode:
        return None
    busy = {ln.strip() for ln in a.stdout.splitlines() if ln.strip()}
    out = []
    for ln in q.stdout.strip().splitlines():
        i, used, uuid = (x.strip() for x in ln.split(","))
        if int(float(used)) < idle_mib and uuid not in busy:
            out.append(int(i))
    return out


def site_settings(ws) -> dict:
    raw = ws.site.extra.get("vllm") or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"[sites.{ws.site.name}.vllm] must be a table")
    unknown = sorted(set(raw) - set(SITE_KEYS))
    if unknown:
        raise ConfigError(f"[sites.{ws.site.name}.vllm]: unknown key(s) {unknown} (known: {', '.join(SITE_KEYS)})")
    if raw.get("executable") and raw.get("python"):
        raise ConfigError(f"[sites.{ws.site.name}.vllm]: set `executable` or `python`, not both")
    env = raw.get("env") or {}
    if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
        raise ConfigError(f"[sites.{ws.site.name}.vllm] env must be a table of strings")
    if raw.get("python"):
        prefix = [os.path.expanduser(raw["python"]), "-m", "vllm.entrypoints.cli.main"]
    else:
        prefix = [os.path.expanduser(raw.get("executable") or "vllm")]
    return {"prefix": prefix, "env": dict(env), "port_start": int(raw.get("port_start", 8000)),
            "idle_mib": int(raw.get("idle_mib", 1024))}


def served_name(group: dict) -> str:
    serve, spec = group["serve"], group.get("spec") or {}
    return str(serve.get("served_model_name") or spec.get("model") or group["model"])


def serve_args(ws, group: dict) -> list[str]:
    """`serve <weights> ...` arguments from [serve] (without host / port, which the backend picks)."""
    serve = group["serve"]
    unknown = sorted(set(serve) - set(ARG_KEYS) - set(FLAG_KEYS) - set(OWN_KEYS))
    if unknown:
        raise ServeError(f"models/{group['model']}.toml [serve]: key(s) {unknown} are not vllm settings vexp maps "
                         f"(mapped: {', '.join(sorted([*ARG_KEYS, *FLAG_KEYS]))}); pass other server flags "
                         f"verbatim in `args = [...]`")
    out = ["serve", resolve_weights(ws, str(serve["weights"])), "--served-model-name", served_name(group)]
    for k, flag in ARG_KEYS.items():
        if k not in serve:
            continue
        v = serve[k]
        if k == "chat_template" and not os.path.isabs(os.path.expanduser(str(v))) and "{" not in str(v):
            v = str(ws.path(str(v)))  # a template file of the workspace
        out += [flag, json.dumps(v) if isinstance(v, (dict, list)) else str(v)]
    for k, flag in FLAG_KEYS.items():
        if serve.get(k) is True:
            out.append(flag)
        elif serve.get(k) not in (None, False):
            raise ServeError(f"models/{group['model']}.toml [serve] {k} must be true or false")
    extra = serve.get("args", [])
    if not isinstance(extra, list) or not all(isinstance(a, (str, int, float)) and not isinstance(a, bool) for a in extra):
        raise ServeError(f"models/{group['model']}.toml [serve] args must be a list of strings")
    return out + [str(a) for a in extra]


def resolve_weights(ws, w: str) -> str:
    p = Path(os.path.expanduser(w))
    if p.is_absolute():
        return str(p)
    for root in (ws.storage, ws.site.extra.get("shared")):
        if root and (Path(os.path.expanduser(str(root))) / p).exists():
            return str(Path(os.path.expanduser(str(root))) / p)
    return w  # a Hub id: vllm downloads it


class VllmServing:
    """One vLLM service per serving group: G // tensor_parallel_size replicas in tmux on 127.0.0.1."""

    def __init__(self, ws):
        self.ws = ws
        self.site = site_settings(ws)
        self.dir = ws.storage_path("serve")
        self.tag = stable_hash(str(Path(ws.storage).resolve()))[:6]

    # -- bookkeeping
    def _state_p(self, key: str) -> Path:
        return self.dir / f"{key}.json"

    def _replicas(self, key: str) -> list[dict]:
        p = self._state_p(key)
        return json.loads(p.read_text()).get("replicas", []) if p.exists() else []

    def _ports_taken(self) -> set[int]:
        if not self.dir.is_dir():
            return set()
        out = set()
        for f in self.dir.glob("*.json"):
            with_ports = json.loads(f.read_text()).get("replicas", [])
            out |= {int(r["port"]) for r in with_ports if tmux_alive(r["session"])}
        return out

    def _free_port(self, taken: set[int]) -> int:
        port = self.site["port_start"]
        while port in taken or port_open(port):
            port += 1
        return port

    def _env(self) -> dict:
        env = dict(self.site["env"])
        exe = self.site["prefix"][0]
        if os.path.isabs(exe):  # the engine's own env first on PATH (its ninja, nvcc wrappers, ...)
            env["PATH"] = os.path.dirname(exe) + os.pathsep + env.get("PATH", os.environ.get("PATH", ""))
        return env

    # -- backend interface
    def up(self, group: dict, gpus: list) -> None:
        key, model = group["key"], group["model"]
        tp = int(group["serve"].get("tensor_parallel_size", 1))
        n = len(gpus) // max(1, tp)
        if n < 1:
            raise ServeError(f"{model}: tensor_parallel_size = {tp} needs {tp} GPUs per replica, the queue gave "
                             f"{len(gpus)} ({gpus}); raise the site's gpu_limit or queue fewer served models at once")
        args = serve_args(self.ws, group)
        if shutil.which("tmux") is None:
            raise ServeError("tmux is not installed on this site")
        want = group["serve"].get("vllm_version")
        if want:
            r = _sh([*self.site["prefix"], "--version"], timeout=300, env={**os.environ, **self._env()})
            got = (r.stdout.strip().splitlines() or ["?"])[-1].strip()
            if r.returncode or got != str(want):
                raise ServeError(f"{model}: [serve] vllm_version = {want!r}, but {' '.join(self.site['prefix'])} "
                                 f"--version gives {got!r}" + (f" (exit {r.returncode})" if r.returncode else ""))
        self.down(group)  # a leftover of this group (same sessions) is replaced, never doubled
        taken, reps = self._ports_taken(), []
        logs = self.ws.storage_path("logs")
        logs.mkdir(parents=True, exist_ok=True)
        for k in range(n):
            dev = ",".join(str(g) for g in gpus[k * tp:(k + 1) * tp])
            port = self._free_port(taken)
            taken.add(port)
            sess = f"vexp-serve-{self.tag}-{key}-r{k}"
            log = logs / f"serve-{model}-{key}-r{k}.log"
            argv = [*self.site["prefix"], *args, "--host", "127.0.0.1", "--port", str(port)]
            env = {**self._env(), "CUDA_VISIBLE_DEVICES": dev}
            q = shlex.quote
            inner = (f"cd {q(str(self.ws.storage))} && echo {q(f'== vexp serve gpus {dev} port {port}: ' + shlex.join(argv))}"
                     f" >> {q(str(log))} && exec env {' '.join(q(f'{a}={b}') for a, b in env.items())} "
                     f"{shlex.join(argv)} >> {q(str(log))} 2>&1")
            r = _sh(["tmux", "new-session", "-d", "-s", sess, inner])
            if r.returncode:
                self._write(key, reps)
                raise ServeError(f"tmux: {r.stderr.strip()}")
            reps.append({"session": sess, "gpus": dev, "port": port, "url": f"http://127.0.0.1:{port}/v1",
                         "log": str(log), "started": time.time()})
            self._write(key, reps)  # recorded at once: down() finds every session started so far

    def _write(self, key: str, reps: list[dict]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        if reps:
            tmp = self._state_p(key).with_suffix(".tmp")
            write_json(tmp, {"replicas": reps})
            os.replace(tmp, self._state_p(key))
        elif self._state_p(key).exists():
            self._state_p(key).unlink()

    def ready(self, group: dict):
        reps = self._replicas(group["key"])
        if not reps:
            raise ServeError(f"no replica of {group['model']} was started")
        dead = [r for r in reps if not tmux_alive(r["session"])]
        if dead:
            last = _last_line(Path(dead[0]["log"]))
            raise ServeError(f"vllm for {group['model']} exited (GPUs {dead[0]['gpus']}, log {dead[0]['log']})"
                             + (f": {last}" if last else ""))
        name = served_name(group)
        if all(endpoint_ready(r["url"], name) for r in reps):
            return {"base_url": reps[0]["url"], "base_urls": [r["url"] for r in reps], "replicas": len(reps)}
        return None

    def down(self, group: dict) -> None:
        for r in self._replicas(group["key"]):
            if tmux_alive(r["session"]):
                _sh(["tmux", "kill-session", "-t", r["session"]])
        self._write(group["key"], [])

    def idle_gpus(self) -> list[int] | None:
        return idle_gpus(self.site["idle_mib"])


def _last_line(p: Path) -> str:
    try:
        lines = [ln.strip() for ln in p.read_text(errors="replace").splitlines()[-20:] if ln.strip()]
    except OSError:
        return ""
    return lines[-1][-300:] if lines else ""


@register_builtin_serving("vllm")
def make(ws):
    return VllmServing(ws)
