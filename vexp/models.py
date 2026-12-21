"""Model specs: `<workspace>/models/<name>.toml`. A model is anything that maps a prompt to text.

Built-in kinds:

    kind = "mock"            # deterministic fake model for demos and tests (no GPU, no network)
    accuracy = 0.7           # share of samples it answers correctly (decided by a hash of the id)

    kind = "openai"          # any OpenAI-compatible chat endpoint (vLLM, SGLang, an API, ...)
    base_url = "http://localhost:8000/v1"
    model = "org/model-name"
    api_key_env = "MY_API_KEY"   # the NAME of an environment variable; never put a key in a file
    temperature = 0.0
    max_tokens = 1024
    timeout_s = 600

Other kinds (local checkpoints, native agent harnesses) are added in `plugins/` with
`@register_model_kind("name")`: a factory `fn(spec) -> callable(prompt, extra) -> dict` returning
at least {"text": ...}.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import os
import time
import tomllib
import urllib.error
import urllib.request

from .config import ConfigError, Workspace
from .io import stable_hash
from .registry import MODEL_IDENTITY, MODEL_KINDS, register_model_kind
from .scorers import _gold_letter

# settings that change outputs; transport settings (timeouts, concurrency) are left out on purpose
# `serve` (server-side settings of a model the queue serves, see serving.py) counts only when present,
# so specs without it keep their identity
IDENTITY_KEYS = ("kind", "model", "accuracy", "temperature", "top_p", "max_tokens", "seed", "system", "serve")


def model_names(ws: Workspace) -> list[str]:
    return sorted(p.stem for p in ws.path("models").glob("*.toml"))


def load_spec(ws: Workspace, name: str) -> dict:
    p = ws.path("models", f"{name}.toml")
    if not p.exists():
        raise ConfigError(f"unknown model {name!r} (have: {', '.join(model_names(ws)) or 'none'})")
    spec = tomllib.loads(p.read_text())
    seen = [name]
    while spec.get("like"):  # `like = "other"`: start from models/other.toml, override what is set here
        base = spec.pop("like")
        if base in seen:
            raise ConfigError(f"models/{name}.toml: `like` loops through {' -> '.join(seen + [base])}")
        bp = ws.path("models", f"{base}.toml")
        if not bp.exists():
            raise ConfigError(f"models/{seen[-1]}.toml: like = {base!r}, but models/{base}.toml does not exist")
        seen.append(base)
        parent = tomllib.loads(bp.read_text())
        if isinstance(parent.get("serve"), dict) and isinstance(spec.get("serve"), dict):
            spec["serve"] = {**parent["serve"], **spec["serve"]}  # override single server settings
        spec = {**parent, **spec}
        spec.pop("name", None)
    spec["name"] = name
    if spec.get("kind") not in MODEL_KINDS:
        raise ConfigError(f"models/{name}.toml: kind {spec.get('kind')!r} not registered (have: {', '.join(sorted(MODEL_KINDS))})")
    for k in spec:
        if k.lower() in ("api_key", "token", "password", "secret"):
            raise ConfigError(f"models/{name}.toml: `{k}` looks like a credential; use api_key_env = \"VAR_NAME\"")
    keys = IDENTITY_KEYS + tuple(k for k in MODEL_IDENTITY.get(spec["kind"], ()) if k not in IDENTITY_KEYS)
    spec["_identity"] = stable_hash({k: spec.get(k) for k in keys if k in spec})  # kind keys: only when set
    return spec


def build(spec: dict):
    return MODEL_KINDS[spec["kind"]](spec)


@register_model_kind("mock")
def _mock(spec: dict):
    acc = float(spec.get("accuracy", 0.7))
    salt = spec.get("name", "mock")

    def call(prompt: str, extra: dict) -> dict:
        s = extra.get("_sample", {})
        h = int(hashlib.sha256(f"{salt}|{s.get('sample_id')}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        spec = extra.get("_spec") or {}
        gold = _gold_letter(s, spec) if spec else str(extra.get("_gold", s.get("answer", "A")))
        n = len(s.get(spec.get("options_key") or "options") or []) or 4
        letters = [chr(65 + i) for i in range(n)]
        if gold in letters and h >= acc:
            wrong = [x for x in letters if x != gold]
            ans = wrong[int(h * 1e6) % len(wrong)]
        else:
            ans = gold
        return {"text": f"Answer: {ans}", "usage": {"prompt_tokens": len(prompt.split()), "completion_tokens": 2}}
    return call


@register_model_kind("openai")
def _openai(spec: dict):
    served = json.loads(os.environ.get("VEXP_SERVE_ENDPOINTS") or "{}")  # set by the queue daemon for its service
    got = served.get(spec.get("name")) or spec.get("base_url", "http://localhost:8000/v1")
    bases = [u.rstrip("/") for u in (got if isinstance(got, list) else [got])]  # replicas: round robin
    turn = itertools.count()
    key = os.environ.get(spec["api_key_env"], "") if spec.get("api_key_env") else "EMPTY"
    timeout = float(spec.get("timeout_s", 600))

    def call(prompt: str, extra: dict) -> dict:
        msgs = []
        if extra.get("system") or spec.get("system"):
            msgs.append({"role": "system", "content": extra.get("system") or spec["system"]})
        content: object = prompt
        if extra.get("images"):  # list of data URLs or http URLs, added by a protocol transform
            content = [*({"type": "image_url", "image_url": {"url": u}} for u in extra["images"]),
                       {"type": "text", "text": prompt}]
        msgs.append({"role": "user", "content": content})
        body = {"model": spec["model"], "messages": msgs, "temperature": spec.get("temperature", 0.0),
                "max_tokens": spec.get("max_tokens", 1024)}
        for k in ("top_p", "seed"):
            if k in spec:
                body[k] = spec[k]
        base = bases[next(turn) % len(bases)]
        req = urllib.request.Request(f"{base}/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read())
        ch = d["choices"][0]
        return {"text": ch["message"].get("content") or "", "finish_reason": ch.get("finish_reason"),
                "usage": d.get("usage", {}), "latency_s": round(time.time() - t0, 3)}
    return call
