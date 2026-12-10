"""Bench specs: `<workspace>/benches/<name>.toml` turns any public benchmark into a ladder.

    name = "mybench"
    data = "datasets/mybench/test.jsonl"   # relative to the site's storage, or absolute
    id_key = "id"                          # becomes sample_id
    stratum_key = "category"               # optional: keep category shares in every budget
    group_key = "image_id"                 # optional: never split one image / passage
    balance_key = "answer"                 # optional: keep gold-answer shares (MCQ)
    answer_key = "answer"
    options_key = "options"                # list field rendered by {options}; MCQ letters follow its order
    image_key = "image"                    # optional (MLLM): field with an image path / URL, or a list of them
    scorer = "mcq_letter"
    default_protocol = "direct"

    [source]                               # provenance, shown in reports
    url = "https://huggingface.co/datasets/..."
    revision = "<commit>"
    license = "..."

    [protocols.direct]                     # one controlled input condition
    prompt = "Question: {question}\\nOptions:\\n{options}\\nAnswer with the option letter."
    [protocols.cot]
    prompt = "...think step by step, then give <answer>X</answer>."
    transform = "my_plugin_protocol"       # optional registered protocol function

The data file is JSONL, one sample per line. `{options}` renders the list field named by
`options_key` (default `options`) as "A. ...\\nB. ...". Any other `{field}` is taken from the sample.

Images (`image_key`): http(s) and data: URLs are passed through; file paths are relative to the
site's storage (or absolute) and are sent inline as base64 data URLs, before any protocol transform
runs (a transform may replace them).
"""
from __future__ import annotations

import base64
import mimetypes
import tomllib
from pathlib import Path

from .config import ConfigError, Workspace
from .io import read_jsonl, stable_hash
from .registry import PROTOCOLS, SCORERS


def bench_names(ws: Workspace) -> list[str]:
    return sorted(p.stem for p in ws.path("benches").glob("*.toml"))


def load_spec(ws: Workspace, name: str) -> dict:
    p = ws.path("benches", f"{name}.toml")
    if not p.exists():
        raise ConfigError(f"unknown bench {name!r} (have: {', '.join(bench_names(ws)) or 'none'}); "
                          f"add benches/{name}.toml or run `vexp new-bench {name}`")
    spec = tomllib.loads(p.read_text())
    spec.setdefault("name", name)
    for k in ("data", "scorer", "protocols"):
        if k not in spec:
            raise ConfigError(f"benches/{name}.toml: missing `{k}`")
    if spec["scorer"] not in SCORERS:
        raise ConfigError(f"benches/{name}.toml: scorer {spec['scorer']!r} not registered (have: {', '.join(sorted(SCORERS))})")
    spec["_hash"] = stable_hash({k: v for k, v in spec.items() if k != "_hash"})
    return spec


# Keys that never change one sample's output under one protocol: provenance, documentation, how the
# ladder is drawn (captured by the manifest checksum instead) and the other protocols.
NOT_IN_RUN_ID = ("name", "source", "method", "notes", "description", "prepare", "default_protocol", "protocols",
                 "budgets", "holdout", "seed", "stratum_key", "group_key", "balance_key", "max_per_group")
# Of those, what the researcher still decides (and confirms): sampling.
SAMPLING_KEYS = ("budgets", "holdout", "seed", "stratum_key", "group_key", "balance_key", "max_per_group")


def run_hash(spec: dict, protocol: str) -> str:
    """run_id_v2: hash of what changes one sample's output under `protocol` (data, keys, scorer, judge,
    this protocol's prompt / system / transform), not provenance, docs, sampling or other protocols."""
    core = {k: v for k, v in spec.items() if not k.startswith("_") and k not in NOT_IN_RUN_ID}
    return stable_hash({**core, "protocol": spec.get("protocols", {}).get(protocol)})


def public_sample(spec: dict, sample: dict) -> dict:
    """The sample as a model may see it: without the gold answer and any `private_keys`."""
    hide = {spec.get("answer_key", "answer"), *spec.get("private_keys", [])}
    return {k: v for k, v in sample.items() if k not in hide}


def load_samples(ws: Workspace, spec: dict) -> list[dict]:
    """Samples of a bench. `data` is one JSONL file or a list of them (e.g. the Easy / Medium / Hard
    parts of one benchmark), read in order; ids must be unique across files."""
    files = spec["data"] if isinstance(spec["data"], list) else [spec["data"]]
    rows = []
    for f in files:
        p = ws.resolve_data(f)
        if not p.exists():
            raise ConfigError(f"bench {spec['name']}: data file not found on site {ws.site.name}: {p}")
        rows += read_jsonl(p)
    idk = spec.get("id_key", "id")
    out, seen = [], set()
    for i, r in enumerate(rows):
        sid = str(r.get(idk, i))
        if sid in seen:
            raise ConfigError(f"bench {spec['name']}: duplicate id {sid!r} in {', '.join(map(str, files))}")
        seen.add(sid)
        out.append({**r, "sample_id": sid})
    return out


def protocol_names(spec: dict) -> list[str]:
    return list(spec.get("protocols", {}))


def default_protocol(spec: dict) -> str:
    return spec.get("default_protocol") or protocol_names(spec)[0]


def _options(sample: dict, spec: dict | None = None) -> str:
    opts = sample.get((spec or {}).get("options_key") or "options") or []
    return "\n".join(f"{chr(65 + i)}. {o}" for i, o in enumerate(opts))


class _Fields(dict):
    def __missing__(self, key):
        raise ConfigError(f"prompt uses {{{key}}} but the sample has no field {key!r}")


def _image_url(ref: str, ws: Workspace | None) -> str:
    if ref.startswith(("http://", "https://", "data:")):
        return ref
    path = ws.resolve_data(ref) if ws is not None else Path(ref)
    if not path.exists():
        raise ConfigError(f"image not found: {path}")
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def images_of(spec: dict, sample: dict, ws: Workspace | None = None) -> list[str]:
    """Image inputs of one sample as URLs, from the bench's `image_key` (empty if none)."""
    key = spec.get("image_key")
    if not key:
        return []
    refs = sample.get(key)
    if refs in (None, "", []):
        raise ConfigError(f"bench {spec['name']}: sample {sample.get('sample_id')!r} has no {key!r}")
    return [_image_url(str(r), ws) for r in (refs if isinstance(refs, list) else [refs])]


def render(spec: dict, protocol: str, sample: dict, ws: Workspace | None = None) -> tuple[str, dict]:
    """Return (prompt text, extra model inputs) for one sample under one protocol."""
    protos = spec.get("protocols", {})
    if protocol not in protos:
        raise ConfigError(f"bench {spec['name']}: unknown protocol {protocol!r} (have: {', '.join(protos)})")
    p = protos[protocol]
    prompt = p["prompt"].format_map(_Fields({**sample, "options": _options(sample, spec)}))
    extra: dict = {}
    images = images_of(spec, sample, ws)
    if images:
        extra["images"] = images
    if p.get("system"):
        extra["system"] = p["system"]
    if p.get("transform"):
        fn = PROTOCOLS.get(p["transform"])
        if fn is None:
            raise ConfigError(f"protocol transform {p['transform']!r} not registered (add it in plugins/)")
        prompt, more = fn(sample, prompt, p)
        extra.update(more or {})
    return prompt, extra
