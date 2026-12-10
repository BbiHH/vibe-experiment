"""Workspace scaffolding: `vexp init`, `vexp new-bench`, `vexp new-model`, the toy example.

`vexp init` works in a new directory or in an existing project: files that already exist are never
overwritten (AGENTS.md gets the core-rules block on top, .gitignore the missing lines, CLAUDE.md /
GEMINI.md a pointer to AGENTS.md; everything else is kept as it is).

The workspace layout and its AGENTS.md come from `vexp/templates/workspace/`. The AGENTS.md
template has a versioned core-rules block (between `<!-- vexp:core-rules vN -->` markers) that
the framework owns, and a project section the user owns; `vexp doctor` warns when the block is
older than this framework, `vexp rules` prints the current one.
"""
from __future__ import annotations

import json
import random
import re
import shutil
from importlib import resources
from pathlib import Path

from .config import ConfigError
from .io import write_jsonl

CORE_RULES_VERSION = 4
_TEMPLATE = resources.files("vexp") / "templates" / "workspace"
_EXAMPLE_ONLY = {"benches/toy.toml", "models/mock-a.toml", "models/mock-b.toml"}


def _merge_existing(rel: str, dst: Path, template_text: str, write: bool = True) -> str:
    """`vexp init` in a directory that already has this file: keep the file, add only what vexp needs."""
    text = dst.read_text()
    if rel == "AGENTS.md":
        if _CORE_RE.search(text):
            return "kept; already has the core rules"
        title, _, rest = text.partition("\n") if text.startswith("# ") else ("# AGENTS.md", "", text)
        write and dst.write_text(f"{title}\n\n{core_rules()}\n\n## Project rules\n\n"
                       "<!-- Your existing instructions, kept as they were; they are this project's rules. -->\n"
                       f"{rest.lstrip(chr(10))}")
        return "kept; core rules added on top, your text is now the project rules"
    if rel == ".gitignore":
        have = {l.strip() for l in text.splitlines()}
        add = [l for l in template_text.splitlines() if l.strip() and not l.startswith("#") and l.strip() not in have]
        if add:
            write and dst.write_text(text.rstrip("\n") + "\n\n# vexp\n" + "\n".join(add) + "\n")
            return f"kept; added {', '.join(add)}"
        return "kept"
    if rel in ("CLAUDE.md", "GEMINI.md") and "AGENTS.md" not in text:
        write and dst.write_text(text.rstrip("\n") + "\n\n@AGENTS.md\n")
        return "kept; now points to AGENTS.md"
    return "kept"


def _walk(node, prefix=""):
    for child in node.iterdir():
        rel = f"{prefix}{child.name}"
        if child.is_dir():
            yield from _walk(child, rel + "/")
        else:
            yield rel, child


def init(target: Path, project: str | None = None, example: bool = False, storage: str | None = None,
         dry_run: bool = False) -> list[str]:
    """Create the workspace files; `dry_run` only lists what would be created, kept or added to."""
    target = Path(target)
    if (target / "vexp.toml").exists():
        raise ConfigError(f"{target} already has a vexp.toml")
    if not dry_run:
        target.mkdir(parents=True, exist_ok=True)
    project = project or target.resolve().name
    written = []
    for rel, src in _walk(_TEMPLATE):
        if rel.endswith(".pyc") or "__pycache__" in rel:
            continue
        if rel in _EXAMPLE_ONLY and not example:
            continue
        text = src.read_text().replace("__PROJECT__", project)
        if rel == "vexp.toml" and storage:
            text = text.replace('storage = "./storage"', f'storage = "{storage}"')
        dst = target / rel
        if dst.exists():  # an existing project: never overwrite its files
            note = _merge_existing(rel, dst, text, write=not dry_run)
            written.append(f"{rel} ({note})")
            continue
        if not dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(text)
        written.append(f"{rel} (new)" if dry_run else rel)
    if dry_run:
        return sorted(written)
    for d in ("manifests", "plugins", "experiments", "benches", "models"):
        (target / d).mkdir(exist_ok=True)
    if example:
        st = Path(storage).expanduser() if storage else Path("storage")
        st = st if st.is_absolute() else target / st  # relative storage is relative to the workspace
        write_jsonl(st / "datasets" / "toy" / "data.jsonl", toy_dataset())
        written.append(f"{st}/datasets/toy/data.jsonl (storage)")
        _confirm_example(target)
        written.append("confirmed.toml (the toy bench and mock models, pre-confirmed for the demo)")
    return sorted(written)


def _confirm_example(target: Path) -> None:
    """The demo workspace is pre-confirmed so its 60-second tour runs; your own benches are not."""
    from . import benches as benches_mod, config, confirm, models as models_mod
    ws = config.load(target)
    for b in benches_mod.bench_names(ws):
        spec = benches_mod.load_spec(ws, b)
        for p in benches_mod.protocol_names(spec):
            confirm.record(ws, "bench", b, confirm.bench_fingerprint(ws, spec, p),
                           "example workspace, pre-confirmed by `vexp init --example`", "init", p)
    for m in models_mod.model_names(ws):
        confirm.record(ws, "model", m, confirm.model_fingerprint(models_mod.load_spec(ws, m)),
                       "example workspace, pre-confirmed by `vexp init --example`", "init")


def toy_dataset(n: int = 400, seed: int = 7) -> list[dict]:
    """Synthetic arithmetic MCQ with 4 strata; a stand-in for a real benchmark in demos and tests."""
    rng = random.Random(seed)
    ops = {"add": lambda a, b: a + b, "sub": lambda a, b: a - b, "mul": lambda a, b: a * b, "mod": lambda a, b: a % b}
    sym = {"add": "+", "sub": "-", "mul": "×", "mod": "mod"}
    rows = []
    for i in range(n):
        op = list(ops)[i % 4] if i % 7 else "mul"  # unequal strata on purpose
        a, b = rng.randint(2, 99), rng.randint(2, 30)
        gold = ops[op](a, b)
        opts = {gold}
        while len(opts) < 4:
            opts.add(gold + rng.choice([-10, -2, -1, 1, 2, 10, 11]))
        opts = sorted(opts, key=lambda _: rng.random())
        rows.append({"id": f"toy-{i:04d}", "category": op, "question": f"What is {a} {sym[op]} {b}?",
                     "options": [str(o) for o in opts], "answer": chr(65 + opts.index(gold))})
    return rows


BENCH_STUB = '''# Bench spec: see docs/ADDING_A_BENCH.md in the vexp repo
name = "{name}"
data = "datasets/{name}/test.jsonl"   # relative to the site's storage, or absolute
id_key = "id"
stratum_key = ""                      # e.g. "category"; empty = no stratification
group_key = ""                        # e.g. "image_id"; empty = every sample is its own group
balance_key = ""                      # e.g. "answer" for MCQ
answer_key = "answer"
image_key = ""                        # MLLM: field with an image path (under storage) or URL, or a list; empty = text only
scorer = "mcq_letter"                 # mcq_letter | exact_match | numeric | mmlupro_regex | mmmu_mcq | mathvista | anls | llm_judge | <plugin>
default_protocol = "direct"

[source]
url = ""        # where the data comes from (required before results are reported)
revision = ""   # commit / version you downloaded
license = ""

[method]        # the evaluation manual: which implementation this bench follows (shown at `vexp confirm`)
reference = ""  # official | lmms-eval | vlmevalkit | lm-eval | own
ref = ""        # repo@commit and file the prompt / parser come from
deviations = [] # every deliberate difference from the reference, one string each

[protocols.direct]
prompt = """Question: {{question}}
Options:
{{options}}
Answer with the option's letter only."""
'''

MODEL_STUB = '''# Model spec: see docs/ADDING_A_BENCH.md#models
kind = "openai"                       # any OpenAI-compatible endpoint (vLLM, SGLang, an API)
base_url = "http://localhost:8000/v1"
model = "{name}"
api_key_env = ""                      # NAME of an env var holding the key; never the key itself
temperature = 0.0
max_tokens = 1024
'''


def new_bench(ws_root: Path, name: str) -> Path:
    p = Path(ws_root) / "benches" / f"{name}.toml"
    if p.exists():
        raise ConfigError(f"{p} exists")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(BENCH_STUB.format(name=name))
    return p


def _q(v) -> str:
    return json.dumps("" if v is None else str(v))  # a JSON string is a valid TOML basic string


# (url fragment, method reference, where the parser comes from, built-in scorer)
KNOWN_BENCHES = [
    ("mmlu-pro", "official", "TIGER-AI-Lab/MMLU-Pro@f418b116 evaluate_from_local.py", "mmlupro_regex"),
    ("mmmu", "official", "MMMU-Benchmark/MMMU@b26bdefc mmmu/utils/eval_utils.py", "mmmu_mcq"),
    ("mathvista", "official", "lupantech/MathVista@24b14781 evaluation/calculate_score.py (no GPT extraction)", "mathvista"),
    ("docvqa", "lmms-eval", "lmms-eval@4be7ee0e lmms_eval/api/metrics.py anls", "anls"),
    ("infographic", "lmms-eval", "lmms-eval@4be7ee0e lmms_eval/api/metrics.py anls", "anls"),
]


def bench_from_import(ws_root: Path, name: str, imp: dict) -> Path:
    """benches/<name>.toml pre-filled from a `vexp.hub.import_split` result."""
    p = Path(ws_root) / "benches" / f"{name}.toml"
    if p.exists():
        raise ConfigError(f"{p} exists")
    g = dict(imp["guess"])
    known = next((k for k in KNOWN_BENCHES if k[0] in imp["url"].lower()), None)
    if known:  # a benchmark vexp has the official parser for
        g["scorer"] = known[3]
    q = "{" + (g["question_key"] or "question") + "}"
    if g["options_key"]:
        direct = f"{q}\nOptions:\n{{options}}\nAnswer with the option's letter only."
        cot = f"{q}\nOptions:\n{{options}}\nThink step by step, then end with \"Answer: <letter>\"."
    else:
        direct = f"{q}\nPut only the final answer in <answer></answer>."
        cot = f"{q}\nThink step by step, then put only the final answer in <answer></answer>."
    lines = [
        f"# Imported from {imp['url']} (config {imp['config']}, split {imp['split']}): {imp['rows']} rows.",
        "# Keys, prompts and scorer below are GUESSES: they change results, so confirm them before running.",
        f"# Columns: {', '.join(imp['columns'])}",
        f"name = {_q(name)}",
        f"data = {_q(imp['data'])}",
        f"id_key = {_q(g['id_key'])}",
        f"stratum_key = {_q(g['stratum_key'])}",
        'group_key = ""                        # e.g. an image or passage id shared by several questions',
        f"balance_key = {_q(g['balance_key'])}",
        f"answer_key = {_q(g['answer_key'] or 'answer')}",
    ]
    if g["options_key"]:
        lines.append(f"options_key = {_q(g['options_key'])}")
    lines += [
        f"image_key = {_q(g['image_key'])}",
        f"scorer = {_q(g['scorer'])}                 # mcq_letter | exact_match | numeric | mmmu_mcq | anls | llm_judge | <plugin>",
        'default_protocol = "direct"', "",
        "[source]", f"url = {_q(imp['url'])}", f"revision = {_q(imp['revision'])}", f"license = {_q(imp['license'])}",
        f"config = {_q(imp['config'])}", f"split = {_q(imp['split'])}", "",
        "[method]        # the evaluation manual: which implementation this bench follows (shown at `vexp confirm`)",
        f"reference = {_q(known[1] if known else '')}  # official | lmms-eval | vlmevalkit | lm-eval | own",
        f"ref = {_q(known[2] if known else '')}",
        "deviations = []", "",
        "[protocols.direct]", f"prompt = {_q(direct)}", "",
        "[protocols.cot]", f"prompt = {_q(cot)}", "",
    ]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines))
    return p


def new_model(ws_root: Path, name: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", name.split("/")[-1]).strip("-").lower()
    p = Path(ws_root) / "models" / f"{safe}.toml"
    if p.exists():
        raise ConfigError(f"{p} exists")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(MODEL_STUB.format(name=name))
    return p


_CORE_RE = re.compile(r"<!-- vexp:core-rules v\d+ -->.*?<!-- /vexp:core-rules -->", re.S)


def core_rules() -> str:
    m = _CORE_RE.search((_TEMPLATE / "AGENTS.md").read_text())
    return m.group(0) if m else ""


def update_core_rules(agents_md: Path) -> str:
    """Replace the core-rules block of a workspace AGENTS.md with the current one, keeping everything
    else (the project rules) as it is. Returns 'updated', 'current' or raises ConfigError."""
    text = agents_md.read_text()
    m = _CORE_RE.search(text)
    if not m:
        raise ConfigError(f"{agents_md} has no vexp core-rules block; paste `vexp rules` into it by hand")
    new = core_rules()
    if m.group(0) == new:
        return "current"
    agents_md.write_text(text[:m.start()] + new + text[m.end():])
    return "updated"


def project_rules(text: str) -> list[str]:
    """The researcher's own lines under '## Project rules' (no headings, comments or blank lines)."""
    text = _CORE_RE.sub("", text)
    m = re.search(r"^## Project rules.*$", text, re.M)
    if not m:
        return []
    body = re.sub(r"<!--.*?-->", "", text[m.end():], flags=re.S)
    return [l for l in body.splitlines() if l.strip() and not l.lstrip().startswith("#")]


# ------------------------------------------------------------------ agent skill

_SKILL = resources.files("vexp") / "templates" / "skill" / "SKILL.md"
# Where each agent loads user- or project-level skills from (Claude Code: .claude/skills;
# Codex and Gemini CLI both read the shared .agents/skills).
SKILL_DIRS = {"claude": ".claude/skills", "codex": ".agents/skills", "gemini": ".agents/skills"}


def skill_text() -> str:
    return _SKILL.read_text()


def install_skill(root: Path, agents: list[str]) -> list[tuple[Path, str]]:
    """Copy SKILL.md to <root>/<agent skills dir>/vexp/SKILL.md; returns (path, 'wrote' | 'up to date')."""
    unknown = [a for a in agents if a not in SKILL_DIRS]
    if unknown:
        raise ConfigError(f"unknown agent(s) {', '.join(unknown)}; choose from {', '.join(SKILL_DIRS)}")
    text, out = skill_text(), []
    for d in dict.fromkeys(SKILL_DIRS[a] for a in agents):
        dst = Path(root).expanduser() / d / "vexp" / "SKILL.md"
        if dst.exists() and dst.read_text() == text:
            out.append((dst, "up to date"))
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text)
        out.append((dst, "wrote"))
    return out
