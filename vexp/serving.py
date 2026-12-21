"""Serving groups for the job queue: which jobs share a model service, how a site's GPUs are split
between services, and the in-flight request budget a service's jobs share.

A model spec opts in with a `[serve]` table: every server-side setting (the served weights and every
server parameter: dtype, max_model_len, image processor settings such as max_pixels, chat template,
...). Generation settings (temperature, max_tokens, system prompt, prompt format) stay outside it:
they are per request, so jobs differing only in them share a service.

    # models/qwen-vl.toml
    kind = "openai"
    model = "qwen-vl"                     # the name requests use
    temperature = 0.0
    [serve]
    weights = "/abs/path/Qwen2.5-VL-7B"   # required: what is served
    dtype = "bfloat16"
    max_model_len = 32768
    max_pixels = 1003520

Group key = hash of the `[serve]` table only (not the model's name): same weights + same server
settings = one service; same name with a different `max_pixels` = two services. `[serve]` also
joins the model identity, since server settings change outputs.

The workspace implements the service with a backend registered by `@register_serving("name")` and
selected with `[queue] serving = "name"`; vexp ships one built-in backend, `vllm` (vllm_serving.py). The
factory `fn(ws)` returns an
object with
    up(group, gpus)    start the group's service on these GPU ids (should return quickly)
    ready(group)       None while starting; when ready, a dict, e.g. {"base_url": "http://host:port/v1"};
                       with several replicas also "base_urls": [...] (jobs send round robin)
    down(group)        stop it and free its GPUs
    idle_gpus()        optional: GPU ids nobody uses (default: `nvidia-smi`, GPUs with no process)
where `group` is {"key", "model", "serve", "spec"} (spec = the model spec without private fields).
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import random
import subprocess
import time
from pathlib import Path

from .config import ConfigError
from .io import stable_hash

GROUP_ALGORITHM = "serve_group_v1"
ENDPOINTS_ENV = "VEXP_SERVE_ENDPOINTS"   # JSON {model name: base_url}, set by the daemon for a job
INFLIGHT_DIR_ENV = "VEXP_INFLIGHT_DIR"   # slot files of the job's service
INFLIGHT_N_ENV = "VEXP_INFLIGHT_SLOTS"   # how many requests the service's jobs may have in flight


def group_of(mspec: dict) -> dict | None:
    """The serving group of a model spec, or None when the model is not served by the queue."""
    serve = mspec.get("serve")
    if serve is None:
        return None
    if not isinstance(serve, dict) or not serve.get("weights"):
        raise ConfigError(f"models/{mspec.get('name')}.toml: [serve] needs `weights` (the served checkpoint): "
                          "jobs share a service only when everything in [serve] is equal")
    key = stable_hash({"algorithm": GROUP_ALGORITHM, "serve": serve})[:12]
    return {"key": key, "model": mspec.get("name"), "serve": serve,
            "spec": {k: v for k, v in mspec.items() if not k.startswith("_")}}


# ------------------------------------------------------------------ GPU split

def targets(groups: list[dict], budget: int) -> dict[str, int]:
    """GPUs each active group should hold: an equal split of `budget`, the remainder (and, when there
    are more groups than GPUs, the GPUs themselves) going to groups in priority order.

    groups: [{"key", "priority", "seq", "incumbent"?}] for every group with queued or running jobs. At equal
    priority a group that already holds a service ("incumbent") comes first, so finishing jobs (which move
    a group's first queued seq) never reorder groups and make services drain and restart in turns."""
    order = sorted(groups, key=lambda g: (-g["priority"], not g.get("incumbent"), g["seq"]))
    out = {g["key"]: 0 for g in order}
    if budget <= 0 or not order:
        return out
    if len(order) > budget:
        for g in order[:budget]:
            out[g["key"]] = 1
        return out
    base, extra = divmod(budget, len(order))
    for i, g in enumerate(order):
        out[g["key"]] = base + (i < extra)
    return out


def nvidia_idle_gpus() -> list[int] | None:
    """GPU indices with no compute process on them, from `nvidia-smi`; None when it is unavailable."""
    def q(*args):
        r = subprocess.run(["nvidia-smi", *args, "--format=csv,noheader"], capture_output=True, text=True, timeout=30)
        if r.returncode:
            raise OSError(r.stderr.strip())
        return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    try:
        gpus = [ln.split(",") for ln in q("--query-gpu=index,uuid")]
        busy = {ln.split(",")[0].strip() for ln in q("--query-compute-apps=gpu_uuid")}
    except (OSError, subprocess.SubprocessError):
        return None
    return [int(i) for i, uuid in gpus if uuid.strip() not in busy]


# ------------------------------------------------------------------ in-flight budget

class Slots:
    """A cross-process semaphore of `n` slot files: one `flock` per request in flight. A process that
    dies releases its slots with its file descriptors."""

    def __init__(self, directory: Path, n: int):
        self.dir = Path(directory)
        self.n = max(1, int(n))
        self.dir.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def take(self):
        order = list(range(self.n))
        while True:
            random.shuffle(order)
            for i in order:
                fh = open(self.dir / f"slot-{i}", "a")
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    fh.close()
                    continue
                try:
                    yield i
                finally:
                    fcntl.flock(fh, fcntl.LOCK_UN)
                    fh.close()
                return
            time.sleep(0.02 + random.random() * 0.03)


def slots_from_env() -> Slots | None:
    d, n = os.environ.get(INFLIGHT_DIR_ENV), os.environ.get(INFLIGHT_N_ENV)
    return Slots(Path(d), int(n)) if d and n else None
