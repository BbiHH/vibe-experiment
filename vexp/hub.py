"""Import a Hugging Face dataset split as a bench: `vexp new-bench <name> --from hf:<org>/<dataset>`.

Standard library only (no `datasets`, no pyarrow): rows come from the public dataset viewer API
(https://huggingface.co/docs/dataset-viewer, endpoints /splits and /rows), the revision from the Hub
API (https://huggingface.co/api/datasets/<repo>). The import writes, under the site's storage:

    datasets/<name>/<split>.jsonl      one row per sample, the dataset's own columns
    datasets/<name>/images/...         image columns downloaded (the viewer's links expire)

and returns what it found (columns, guessed keys) so `scaffold` can pre-fill benches/<name>.toml.
Guesses are only a starting point: the prompt, scorer and keys change results, so the researcher
confirms them before the first run.

Gated datasets: put a token in an environment variable (default HF_TOKEN); it is sent only to
huggingface.co hosts and never written anywhere.
"""
from __future__ import annotations

import json
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__
from .config import ConfigError
from .io import write_jsonl

API = "https://datasets-server.huggingface.co"
HUB = "https://huggingface.co/api/datasets"
PAGE = 100   # the viewer's maximum rows per request
PAUSE = 0.5  # seconds between row pages

ID_KEYS = ("id", "idx", "index", "question_id", "qid", "sample_id", "uid")
STRATUM_KEYS = ("category", "subject", "task", "type", "subfield", "subcategory", "question_type",
                "l2-category", "l2_category", "skill", "domain", "split_type")
QUESTION_KEYS = ("question", "query", "prompt", "problem", "instruction", "input", "text")
OPTION_KEYS = ("options", "choices", "candidates", "option_list")
ANSWER_KEYS = ("answer", "label", "gold", "target", "correct_answer", "solution", "output")
SPLIT_PREFERENCE = ("test", "validation", "val", "dev", "testmini", "train")


def _wait(e: urllib.error.HTTPError | None, attempt: int) -> float:
    """Seconds to wait before retrying: the server's Retry-After if it gives one, else backoff."""
    ra = e.headers.get("Retry-After") if e is not None and e.headers else None
    try:
        return min(120.0, float(ra)) if ra else min(60.0, 5.0 * 2 ** attempt)
    except ValueError:
        return min(60.0, 5.0 * 2 ** attempt)


def _get(url: str, token: str | None = None, raw: bool = False, tries: int = 6):
    headers = {"User-Agent": f"vexp/{__version__}"}
    if token and urllib.parse.urlparse(url).hostname.endswith("huggingface.co"):
        headers["Authorization"] = f"Bearer {token}"
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                body = r.read()
            return body if raw else json.loads(body)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                time.sleep(_wait(e, attempt))
                continue
            if e.code == 429:
                raise ConfigError("Hugging Face is rate-limiting requests; wait a few minutes and run the same "
                                  "command again, or set a token (--token-env, default HF_TOKEN)") from None
            body = e.read().decode(errors="replace")
            detail = "" if body.lstrip().startswith("<") else f": {body[:300]}"
            raise ConfigError(f"Hugging Face request failed (HTTP {e.code}){detail}") from None
        except urllib.error.URLError as e:
            if attempt < tries - 1:
                time.sleep(_wait(None, attempt))
                continue
            raise ConfigError(f"cannot reach Hugging Face: {e.reason}") from None


def parse_ref(ref: str) -> str:
    if not ref.startswith("hf:") or ref.count("/") != 1:
        raise ConfigError(f"--from must look like hf:<org>/<dataset>, got {ref!r}")
    return ref[3:]


def pick_split(repo: str, config: str | None, split: str | None, token: str | None) -> tuple[str, str]:
    q = urllib.parse.urlencode({"dataset": repo})
    found = [(s["config"], s["split"]) for s in _get(f"{API}/splits?{q}", token).get("splits", [])]
    if not found:
        raise ConfigError(f"{repo}: the dataset viewer lists no splits (private, gated without a token, or not converted)")
    configs = sorted({c for c, _ in found})
    if config is None:
        config = "default" if "default" in configs else (configs[0] if len(configs) == 1 else None)
        if config is None:
            raise ConfigError(f"{repo} has several configs; pick one with --config: {', '.join(configs)}")
    splits = [s for c, s in found if c == config]
    if not splits:
        raise ConfigError(f"{repo}: no config {config!r} (have: {', '.join(configs)})")
    if split is None:
        split = next((s for s in SPLIT_PREFERENCE if s in splits), splits[0] if len(splits) == 1 else None)
        if split is None:
            raise ConfigError(f"{repo}/{config} has several splits; pick one with --split: {', '.join(splits)}")
    elif split not in splits:
        raise ConfigError(f"{repo}/{config}: no split {split!r} (have: {', '.join(splits)})")
    return config, split


def fetch_rows(repo: str, config: str, split: str, token: str | None, log=print) -> tuple[list[dict], list[dict]]:
    features, rows, offset, total = [], [], 0, None
    while total is None or offset < total:
        q = urllib.parse.urlencode({"dataset": repo, "config": config, "split": split, "offset": offset, "length": PAGE})
        page = _get(f"{API}/rows?{q}", token)
        features = features or page.get("features", [])
        total = page.get("num_rows_total", 0) if total is None else total
        batch = [r["row"] for r in page.get("rows", [])]
        if not batch:
            break
        rows += batch
        offset += len(batch)
        time.sleep(PAUSE)  # stay well under the viewer's anonymous rate limit
        if offset % (PAGE * 10) == 0 or offset >= total:
            log(f"[vexp]   {offset}/{total} rows")
    return features, rows


def _image_columns(features: list[dict]) -> list[str]:
    def is_img(t) -> bool:
        if not isinstance(t, dict):
            return False
        if t.get("_type") == "Image":
            return True
        return t.get("_type") in ("List", "Sequence", "LargeList") and is_img(t.get("feature"))
    return [f["name"] for f in features if is_img(f.get("type"))]


def _first(cols: list[str], names: tuple) -> str | None:
    low = {c.lower(): c for c in cols}
    return next((low[n] for n in names if n in low), None)


def guess(rows: list[dict], cols: list[str], images: list[str]) -> dict:
    """Best-effort key guesses for the bench stub (the researcher confirms them)."""
    g: dict = {"image_key": images[0] if images else None}
    idk = _first(cols, ID_KEYS)
    g["id_key"] = idk if idk and len({str(r.get(idk)) for r in rows}) == len(rows) else None
    strata = [c for c in cols if c.lower() in STRATUM_KEYS and 1 < len({str(r.get(c)) for r in rows}) <= 50]
    g["stratum_key"] = strata[0] if strata else None
    g["question_key"] = _first(cols, QUESTION_KEYS)
    opt = _first(cols, OPTION_KEYS)
    g["options_key"] = opt if opt and all(isinstance(r.get(opt), list) for r in rows[:50]) else None
    g["answer_key"] = _first(cols, ANSWER_KEYS)
    if g["options_key"]:
        g["scorer"], g["balance_key"] = "mcq_letter", g["answer_key"]
    else:
        vals = [r.get(g["answer_key"]) for r in rows[:200]] if g["answer_key"] else []
        numeric = vals and all(isinstance(v, (int, float)) or _is_number(v) for v in vals)
        g["scorer"], g["balance_key"] = ("numeric" if numeric else "exact_match"), None
    return g


def _is_number(v) -> bool:
    try:
        float(str(v).replace(",", ""))
        return True
    except ValueError:
        return False


def import_split(storage: Path, name: str, ref: str, config: str | None = None, split: str | None = None,
                 sample: int | None = None, seed: int = 0, token_env: str = "HF_TOKEN", log=print) -> dict:
    repo = parse_ref(ref)
    token = os.environ.get(token_env) or None
    config, split = pick_split(repo, config, split, token)
    log(f"[vexp] importing {repo} (config {config}, split {split})")
    meta = _get(f"{HUB}/{repo}", token)
    features, rows = fetch_rows(repo, config, split, token, log)
    if not rows:
        raise ConfigError(f"{repo}/{config}/{split}: no rows")
    for i, r in enumerate(rows):
        r.setdefault("row_idx", i)
    if sample and sample < len(rows):  # a uniform random subset keeps the pool representative
        rows = random.Random(seed).sample(rows, sample)
        rows.sort(key=lambda r: r["row_idx"])
    cols = [f["name"] for f in features]
    images = _image_columns(features)
    rel = Path("datasets") / name
    out_dir = Path(storage) / rel

    jobs = []
    for r in rows:
        for col in images:
            v = r.get(col)
            items = v if isinstance(v, list) else [v]
            paths = []
            for j, item in enumerate(items):
                if not isinstance(item, dict) or not item.get("src"):
                    continue
                ext = Path(urllib.parse.urlparse(item["src"]).path).suffix or ".png"
                fname = f"{r['row_idx']}_{col}" + (f"_{j}" if isinstance(v, list) else "") + ext
                jobs.append((item["src"], out_dir / "images" / fname))
                paths.append((rel / "images" / fname).as_posix())
            r[col] = paths if isinstance(v, list) else (paths[0] if paths else None)
    if jobs:
        log(f"[vexp]   downloading {len(jobs)} images")

        def fetch(job):
            src, dst = job
            if not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(_get(src, token, raw=True))
        with ThreadPoolExecutor(max_workers=8) as ex:
            list(ex.map(fetch, jobs))

    data = out_dir / f"{split}.jsonl"
    write_jsonl(data, rows)
    g = guess(rows, cols, images)
    if not g["id_key"]:
        g["id_key"] = "row_idx"
    card = meta.get("cardData") or {}
    return {"repo": repo, "config": config, "split": split, "rows": len(rows), "images": len(jobs),
            "columns": cols, "data": (rel / f"{split}.jsonl").as_posix(), "data_path": data,
            "revision": meta.get("sha", ""), "license": str(card.get("license", "")),
            "url": f"https://huggingface.co/datasets/{repo}", "guess": g}
