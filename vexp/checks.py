"""Registered checks: PASS / WARN / FAIL per rule, so a person (or an agent) reads a verdict and
only the flagged samples, never every output.

    run checks       coverage, infra errors, parse failures, truncation, one answer dominating,
                     manifest unchanged since the run
    workspace checks (`vexp doctor`) config, sites, data files, manifests, models, credentials

Add a rule = add one function with @run_check / @ws_check. Thresholds live in vexp.toml
`[checks]` (defaults below).
"""
from __future__ import annotations

import re
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import benches, manifests, models
from .config import ConfigError, Workspace
from .io import read_json, read_jsonl

LEVELS = {"PASS": 0, "WARN": 1, "FAIL": 2}
DEFAULTS = {"max_unparsed_rate": 0.05, "max_truncated_rate": 0.02, "max_answer_share": 0.6}
RUN_CHECKS: dict = {}
WS_CHECKS: dict = {}


@dataclass
class Finding:
    check: str
    level: str
    message: str
    samples: list = field(default_factory=list)


def run_check(name):
    def deco(fn):
        RUN_CHECKS[name] = fn
        return fn
    return deco


def ws_check(name):
    def deco(fn):
        WS_CHECKS[name] = fn
        return fn
    return deco


def _thr(ws: Workspace) -> dict:
    return {**DEFAULTS, **ws.data.get("checks", {})}


# ------------------------------------------------------------------ run checks

@run_check("coverage")
def _coverage(ws, meta, preds):
    m = meta["metrics"]
    if m["n_scored"] == m["n_total"]:
        return Finding("coverage", "PASS", f"{m['n_scored']}/{m['n_total']} scored")
    bad = [p["sample_id"] for p in preds if p.get("status") != "ok"]
    return Finding("coverage", "FAIL", f"{m['n_scored']}/{m['n_total']} scored, {m['n_error']} errors, "
                   f"{m['n_missing']} missing (re-run the same command to resume)", bad)


@run_check("unparsed")
def _unparsed(ws, meta, preds):
    ok = [p for p in preds if p.get("status") == "ok"]
    bad = [p["sample_id"] for p in ok if p.get("parse_status") == "unparsed"]
    rate = len(bad) / len(ok) if ok else 0
    lvl = "WARN" if rate > _thr(ws)["max_unparsed_rate"] else "PASS"
    return Finding("unparsed", lvl, f"{len(bad)} unparsed ({100 * rate:.1f}%)", bad)


@run_check("empty_output")
def _empty(ws, meta, preds):
    ok = [p for p in preds if p.get("status") == "ok"]
    bad = [p["sample_id"] for p in ok if not (p.get("response") or "").strip()]
    return Finding("empty_output", "WARN" if bad else "PASS", f"{len(bad)} empty replies", bad)


@run_check("truncated")
def _truncated(ws, meta, preds):
    ok = [p for p in preds if p.get("status") == "ok"]
    bad = [p["sample_id"] for p in ok if p.get("finish_reason") == "length"]
    rate = len(bad) / len(ok) if ok else 0
    lvl = "WARN" if rate > _thr(ws)["max_truncated_rate"] else "PASS"
    return Finding("truncated", lvl, f"{len(bad)} hit max_tokens ({100 * rate:.1f}%)", bad)


def _answer_key(v) -> str:
    """Compare answers as the scorer would: 94, "94" and 94.0 are the same answer."""
    try:
        f = float(str(v).replace(",", ""))
        return str(int(f)) if f.is_integer() else repr(f)
    except (TypeError, ValueError):
        return str(v)


@run_check("answer_bias")
def _answer_bias(ws, meta, preds):
    parsed = [_answer_key(p["parsed"]) for p in preds if p.get("status") == "ok" and p.get("parsed") is not None]
    if len(parsed) < 8:
        return Finding("answer_bias", "PASS", "too few answers to judge")
    v, c = Counter(parsed).most_common(1)[0]
    share = c / len(parsed)
    gold_share = Counter(_answer_key(p.get("gold_norm", p.get("gold"))) for p in preds if p.get("status") == "ok")[v] / len(parsed)
    lvl = "WARN" if share > _thr(ws)["max_answer_share"] and share > gold_share + 0.2 else "PASS"
    return Finding("answer_bias", lvl, f"most common answer {v!r}: {100 * share:.0f}% (gold share {100 * gold_share:.0f}%)")


@run_check("manifest_unchanged")
def _manifest(ws, meta, preds):
    try:
        now = manifests.checksum(ws, meta["bench"], meta["split"], meta.get("manifest_version", "v1"))
    except (FileNotFoundError, ConfigError):
        return Finding("manifest_unchanged", "FAIL", "manifest file is gone")
    if now != meta["manifest_sha256"]:
        return Finding("manifest_unchanged", "FAIL", "manifest changed since this run; results are not comparable")
    return Finding("manifest_unchanged", "PASS", "same samples as frozen")


def check_run(ws: Workspace, run_dir: Path) -> list[Finding]:
    meta = read_json(run_dir / "run.json")
    preds = read_jsonl(run_dir / "predictions.jsonl")
    return [f for fn in RUN_CHECKS.values() if (f := fn(ws, meta, preds))]


# ------------------------------------------------------------------ workspace checks

@ws_check("sites")
def _sites(ws):
    out = []
    for n, s in ws.sites().items():
        if s.host is None and n == ws.site.name:
            if not s.storage.exists():
                out.append(Finding("sites", "FAIL", f"site {n}: storage {s.storage} does not exist (mkdir it or fix vexp.toml)"))
        if s.host and not str(s.workspace).startswith("/"):
            out.append(Finding("sites", "FAIL", f"site {n}: remote workspace must be an absolute path"))
    return out or [Finding("sites", "PASS", f"current site {ws.site.name}; writes only to: "
                           + ", ".join(str(p) for p in ws.write_roots()))]


@ws_check("benches")
def _benches(ws):
    out = []
    for b in benches.bench_names(ws):
        try:
            spec = benches.load_spec(ws, b)
        except (ConfigError, ValueError) as e:
            out.append(Finding("benches", "FAIL", str(e)))
            continue
        files = spec["data"] if isinstance(spec["data"], list) else [spec["data"]]
        absent = [str(ws.resolve_data(f)) for f in files if not ws.resolve_data(f).exists()]
        if ws.site.host is None and absent:
            out.append(Finding("benches", "WARN", f"{b}: data not on this site ({', '.join(absent)})"))
        elif not spec.get("source", {}).get("url"):
            out.append(Finding("benches", "WARN", f"{b}: [source] url is empty (cite where the data comes from)"))
        if not spec.get("method", {}).get("reference"):
            out.append(Finding("benches", "WARN", f"{b}: no [method] reference (which official or community "
                               "implementation does it follow?)"))
        elif not ws.path("benches", f"{b}.md").exists():
            out.append(Finding("benches", "WARN", f"{b}: no evaluation manual (`vexp manual {b}`)"))
        probs = manifests.verify(ws, b)
        if probs and probs != [f"manifests/{b}: not frozen"]:
            out += [Finding("benches", "FAIL", p) for p in probs]
        elif probs:
            out.append(Finding("benches", "WARN", f"{b}: not frozen yet (`vexp freeze {b}`)"))
    return out or [Finding("benches", "PASS", f"{len(benches.bench_names(ws))} bench(es) OK")]


@ws_check("models")
def _models(ws):
    out = []
    for m in models.model_names(ws):
        try:
            models.load_spec(ws, m)
        except ConfigError as e:
            out.append(Finding("models", "FAIL", str(e)))
    return out or [Finding("models", "PASS", f"{len(models.model_names(ws))} model(s) OK")]


_SECRET_NAMES = re.compile(r"(^|/)(\.env(\..*)?|.*\.(pem|key|token)|id_rsa.*|id_ed25519.*|\.netrc)$")
_SECRET_TEXT = re.compile(r"(sk-[A-Za-z0-9]{20,}|hf_[A-Za-z0-9]{30,}|ghp_[A-Za-z0-9]{30,})")


@ws_check("credentials")
def _credentials(ws):
    try:
        files = subprocess.run(["git", "ls-files"], cwd=ws.root, capture_output=True, text=True, check=True).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        files = [str(p.relative_to(ws.root)) for p in ws.root.rglob("*") if p.is_file() and ".git" not in p.parts]
    bad = [f for f in files if _SECRET_NAMES.search(f)]
    for f in files:
        p = ws.root / f
        if p.suffix in (".toml", ".md", ".json", ".py", ".txt", ".yaml", ".yml") and p.is_file() and p.stat().st_size < 2_000_000:
            if _SECRET_TEXT.search(p.read_text(errors="ignore")):
                bad.append(f)
    if bad:
        return [Finding("credentials", "FAIL", "possible credentials in the workspace (remove them, use env vars)", sorted(set(bad)))]
    return [Finding("credentials", "PASS", "no credential-like files or strings")]


@ws_check("confirmations")
def _confirmations(ws):
    from . import confirm
    try:
        mode = confirm.mode(ws)
    except ConfigError as e:
        return [Finding("confirmations", "FAIL", str(e))]
    if mode == "off":
        return [Finding("confirmations", "WARN", "[confirm] mode = off: settings that change results run without the researcher's yes")]
    todo = []
    for b in benches.bench_names(ws):
        try:
            spec = benches.load_spec(ws, b)
        except ConfigError:
            continue
        todo += [f"{b}/{p}" for p in benches.protocol_names(spec)
                 if not confirm.is_confirmed(ws, "bench", b, confirm.bench_fingerprint(ws, spec, p), p)]
    for m in models.model_names(ws):
        try:
            if not confirm.is_confirmed(ws, "model", m, confirm.model_fingerprint(models.load_spec(ws, m))):
                todo.append(m)
        except ConfigError:
            continue
    if todo:
        return [Finding("confirmations", "WARN", f"{len(todo)} not confirmed (only smoke runs allowed; "
                        "`vexp confirm ... --show` lists the values to show the researcher)", todo)]
    return [Finding("confirmations", "PASS", f"mode {mode}; every bench / protocol and model is confirmed")]


@ws_check("agent_rules")
def _agent_rules(ws):
    from .scaffold import CORE_RULES_VERSION
    p = ws.path("AGENTS.md")
    if not p.exists():
        return [Finding("agent_rules", "WARN", "no AGENTS.md (run `vexp init` in an empty dir to see the template)")]
    m = re.search(r"vexp:core-rules v(\d+)", p.read_text())
    if not m:
        return [Finding("agent_rules", "WARN", "AGENTS.md has no vexp core-rules block")]
    if int(m.group(1)) < CORE_RULES_VERSION:
        return [Finding("agent_rules", "WARN", f"core rules v{m.group(1)} < v{CORE_RULES_VERSION}; `vexp rules --update` "
                                               "rewrites the core block and keeps your project rules")]
    from .scaffold import project_rules
    n = len(project_rules(p.read_text()))
    tail = (f"{n} project rule line(s)" if n else
            "project rules still empty: write how runs are done here (AGENTS.md, Experiment rules)")
    return [Finding("agent_rules", "PASS", f"core rules v{m.group(1)}; {tail}")]


def check_workspace(ws: Workspace) -> list[Finding]:
    out = []
    for fn in WS_CHECKS.values():
        out += fn(ws)
    return out


def worst(findings: list[Finding]) -> str:
    return max((f.level for f in findings), key=LEVELS.get, default="PASS")


def render(findings: list[Finding], show: int = 8) -> str:
    lines = []
    for f in findings:
        lines.append(f"{f.level:<4}  {f.check:<18} {f.message}")
        if f.samples and f.level != "PASS":
            more = f" … (+{len(f.samples) - show})" if len(f.samples) > show else ""
            lines.append(f"      {'':<18} {', '.join(map(str, f.samples[:show]))}{more}")
    lines.append(f"==> {worst(findings)}")
    return "\n".join(lines)
