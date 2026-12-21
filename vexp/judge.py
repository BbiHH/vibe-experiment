r"""LLM-judge scoring with a persistent verdict cache, for answers no rule can check (open-ended,
paraphrased, unit conversions).

A judge is an ordinary model spec in `models/` (any kind, usually `openai`). The bench names it:

    scorer = "llm_judge"
    [judge]
    model = "deepseek-chat"                     # models/deepseek-chat.toml
    system = "You grade answers."               # optional
    prompt = '''Question: {question}
    Ground truth: {gold}
    Prediction: {prediction}
    Reply "Score: 1" if they match in meaning, else "Score: 0".'''
    extract = "<answer>(.*?)</answer>"         # optional: no match -> unparsed, no judge call
    verdict = 'score\s*[:：]\s*([01])'            # optional (this is the default); last match, "1" = correct

`{prediction}` is the extracted answer (or the whole reply), `{gold}` the sample's answer, any other
`{field}` comes from the sample. The `[judge]` block is part of the bench spec hash and the judge
model's identity is part of the run id, so changing the judge never mixes with older runs.

Every judge reply is cached in `<storage>/judge_cache/<judge>-<identity>.jsonl`, keyed by the judge
identity and the exact messages: re-scoring and ladder climbs never pay twice for a verdict.
`VEXP_JUDGE_OFFLINE=1` forbids new judge calls (a cache miss is an error). A reply without a verdict
is not cached and the sample is recorded as an error (retried on resume, never scored).

Ported from binbench minibench/judge.py @7320e2a (cache layout, offline switch, retries); here the
judge is a vexp model spec instead of a separate judge config.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

from . import models
from .config import ConfigError, Workspace
from .io import stable_hash
from .registry import register_scorer

DEFAULT_VERDICT = r"score\s*[:：]\s*([01])"
_LOCK = threading.Lock()
_CACHES: dict[str, dict[str, dict]] = {}


class JudgeError(RuntimeError):
    pass


def setup(ws: Workspace, spec: dict) -> dict | None:
    """Resolve a bench's [judge] block: the judge model spec and its cache file (None if no judge)."""
    j = spec.get("judge")
    if not j:
        return None
    for k in ("model", "prompt"):
        if not j.get(k):
            raise ConfigError(f"benches/{spec['name']}.toml: [judge] needs `{k}`")
    mspec = models.load_spec(ws, j["model"])
    cache = ws.storage_path("judge_cache", f"{mspec['name']}-{mspec['_identity'][:10]}.jsonl")
    return {"cfg": j, "mspec": mspec, "cache": str(cache)}


def identity(ws: Workspace, spec: dict) -> str | None:
    j = spec.get("judge")
    return models.load_spec(ws, j["model"])["_identity"] if j and j.get("model") else None


def _cache(path: str) -> dict[str, dict]:
    if path not in _CACHES:
        rows: dict[str, dict] = {}
        p = Path(path)
        if p.exists():
            for ln in p.read_text(encoding="utf-8").splitlines():
                if ln.strip():
                    r = json.loads(ln)
                    rows[r["key"]] = r
        _CACHES[path] = rows
    return _CACHES[path]


def ask(jd: dict, system: str, prompt: str, verdict_re: str, retries: int = 3) -> tuple[str, bool]:
    """(judge reply, from_cache). Raises JudgeError after `retries` failures or when offline."""
    key = stable_hash({"judge": jd["mspec"]["_identity"], "system": system, "prompt": prompt})
    with _LOCK:
        hit = _cache(jd["cache"]).get(key)
    if hit:
        return hit["response"], True
    if os.environ.get("VEXP_JUDGE_OFFLINE") == "1":
        raise JudgeError("judge offline (VEXP_JUDGE_OFFLINE=1) and no cached verdict")
    call = models.build(jd["mspec"])
    err: Exception | None = None
    for attempt in range(retries):
        try:
            text = call(prompt, {"system": system} if system else {}).get("text", "")
        except Exception as e:  # transport errors: retry with backoff
            err = e
            time.sleep(min(2 ** attempt, 8))
            continue
        if re.findall(verdict_re, text, re.IGNORECASE):  # only replies with a verdict are cached
            rec = {"key": key, "judge": jd["mspec"]["name"], "system": system, "prompt": prompt,
                   "response": text, "time": time.time()}
            with _LOCK:
                p = Path(jd["cache"])
                p.parent.mkdir(parents=True, exist_ok=True)
                with open(p, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                _cache(jd["cache"])[key] = rec
            return text, False
        err = JudgeError(f"no verdict matching {verdict_re!r} in judge reply: {text[:200]!r}")
    raise JudgeError(f"judge {jd['mspec']['name']} failed after {retries} attempts: {err}")


class _Fields(dict):
    def __missing__(self, key):
        raise ConfigError(f"[judge] prompt uses {{{key}}} but the sample has no field {key!r}")


@register_scorer("llm_judge", uses_judge=True)
def llm_judge(response: str, sample: dict, spec: dict) -> dict:
    jd = spec.get("_judge")
    if not jd:
        raise ConfigError(f"bench {spec.get('name')}: scorer llm_judge needs a [judge] block")
    cfg = jd["cfg"]
    text = response or ""
    if cfg.get("extract"):
        m = re.findall(cfg["extract"], text, re.DOTALL)
        pred = m[-1].strip() if m else None
    else:
        pred = text.strip() or None
    if pred is None:
        return {"parsed": None, "parse_status": "unparsed", "correct": 0}
    gold = sample.get(spec.get("answer_key", "answer"))
    prompt = cfg["prompt"].format_map(_Fields({**sample, "gold": gold, "prediction": pred}))
    verdict_re = cfg.get("verdict", DEFAULT_VERDICT)
    reply, cached = ask(jd, cfg.get("system", ""), prompt, verdict_re)
    v = re.findall(verdict_re, reply, re.IGNORECASE)[-1]
    return {"parsed": pred, "parse_status": "ok", "correct": int(str(v).strip() == "1"),
            "judge_reply": reply[:300], "judge_cached": cached}
