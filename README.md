<div align="center">

<img src="docs/assets/vexp-logo.png" width="120" alt="vexp logo">

# vibe-experiment

### Vibe-experiment. Don't vibe-engineer.

**You asked your agent a five-minute question. It built an eval pipeline.**

vexp is a plug-in for Claude Code, Codex and Gemini CLI that keeps LLM and MLLM experiments<br>
small, reusable and verified in minutes, with your own benches and your own metrics.<br>
**Build a personal bench around your own research questions, and test every idea on it in minutes.**

![python](https://img.shields.io/badge/python-3.11%2B-blue)
![dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)
![license](https://img.shields.io/badge/license-MIT-green)
![agents](https://img.shields.io/badge/agents-Claude%20Code%20%7C%20Codex%20%7C%20Gemini%20CLI-8A2BE2)
![models](https://img.shields.io/badge/models-LLM%20%7C%20MLLM-orange)

[What is this?](#-what-is-this) · [Sound familiar?](#-sound-familiar) · [What you get](#-what-you-get) · [How it's built](#-how-its-built) · [Get started](#-get-started) · [Your bench](#-your-bench-your-metric) · [Just ask](#-just-ask) · [FAQ](#-faq) · [中文](README.zh-CN.md)

</div>

<p align="center">
<img src="docs/assets/readme-cover.jpg" width="900" alt="vexp: the eval plug-in for Claude Code, Codex and Gemini CLI"><br>
<sub>Cover illustration; the commands in it are schematic. Real commands and real output: <a href="#-get-started">Get started</a>.</sub>
</p>

## 📖 What is this?

**Who it's for.** Anyone who evaluates LLMs or multimodal LLMs (researchers, people training or
fine-tuning models, people tuning prompts) and wants a coding agent to do the legwork.

**The problem.** Most days of model research are a string of small questions. Is the new checkpoint
better? Did the fine-tune break math? Is the model actually looking at the image? Each one should take
minutes. Hand one to a coding agent, though, and it treats it as a software project: a new data
loader, a new prompt, a new answer parser, then the whole benchmark or 50 random samples, and finally
two accuracies that can't be compared with yesterday's. You spend hours and quota, and you get a
number you can't trust.

**What vexp does.** It gives the agent the research habits it is missing, in three parts:

1. **A skill** the agent reads: start small, compare on the same samples, report a verdict, and ask you
   before changing anything that affects results.
2. **A CLI with 25 verbs**, so each step is one command (`freeze`, `run`, `compare`, …), not new code.
3. **A workspace layout**: benchmarks, models, frozen sample ids and experiment records in a small git
   repo you own.

**Your personal bench.** Public leaderboards rarely ask your question. With vexp you assemble your
own bench for your research: pick the public benchmarks that matter to you, add your own probe sets
(a JSONL file of the cases you care about), choose or write the metric, and write down how each one
is evaluated. Freeze it once, and every new idea, prompt or checkpoint is a quick, paired test on the
same samples, comparable with everything you ran before.

**What you get back.** An answer in minutes from 32–128 frozen, representative samples. It says
whether the difference is real or noise, and it leaves a record that you, a collaborator or another
agent can pick up later.

<details>
<summary><b>For agents: the same thing as facts</b></summary>

```text
name         vibe-experiment; CLI and Python package: vexp; Python >= 3.11, no dependencies
purpose      small, repeatable, paired experiments on LLMs / MLLMs, run by a coding agent
use when     the user asks a quick empirical question about a model, checkpoint, prompt,
             condition or answer parser ("is B better than A?", "where does it fail?")
not for      official benchmark numbers for a paper: use lm-eval, VLMEvalKit, OpenCompass
bench        a JSONL file + benches/<name>.toml (prompt protocols, scorer, stratum keys)
model        models/<name>.toml pointing at any OpenAI-compatible endpoint
sample sets  frozen, nested: smoke (4) ⊂ quick (32) ⊂ standard (64) ⊂ validation (128), + holdout
loop         freeze -> run -> check -> compare -> cases -> card / log
outputs      PASS / WARN / FAIL checks; "clear difference" / "likely difference" /
             "not distinguishable at this budget"; experiment cards in experiments/
reuse        model outputs are cached; changing a scorer re-scores with zero model calls
ask first    new benches, prompts or model settings; validation, holdout or full runs
read next    `vexp skill` (the full rules), then the workspace's AGENTS.md
```
</details>

## 😩 Sound familiar?

| 😩 Your agent today | 😎 Your agent with vexp |
|---|---|
| Turns a quick question into an engineering project | Answers it in a few steps |
| Burns your quota on plumbing | Spends it on your question |
| Runs the whole benchmark for every idea | Starts small, scales up only when it matters |
| Reports a number you can't trust | Tells you whether the difference is real |
| Moves the goalposts between runs | Keeps every experiment fixed and comparable |
| Mistakes broken plumbing for model behaviour | Keeps infrastructure problems apart from model failures |
| Pays again for every change | Reuses every answer it already has |
| Forgets everything by tomorrow | Picks up exactly where the last session stopped |
| Leaves data, eval code and results scattered | Keeps them in one place you own |

## ✨ What you get

- 🧠 **Your intent, handed to your agent.** Claude Code, Codex and Gemini CLI work like researchers, not engineers.
- 🪜 **Small first.** Frozen, representative sample sets; most ideas are settled on the smallest one.
- ♻️ **Nothing paid for twice.** Answers are reused across runs, sample sizes and metric changes.
- 🧰 **Your bench, your metric.** Any data, any scoring rule, no pipeline to build.
- 📥 **Public benchmarks in one step.** Import from Hugging Face.
- ⚖️ **Verdicts, not just numbers.** Every comparison says whether the difference is real.
- 🛡️ **Honest by default.** Fixed samples, fixed settings, failures you can trust.
- 📝 **Experiments that write themselves up.** Any agent or collaborator can continue.
- 🖥️ **Laptop to GPU server.** The same workflow, local or remote.
- 🖼️ **LLMs and multimodal LLMs.** Any OpenAI-compatible endpoint.
- 🪶 **Zero dependencies.** Plain files in your own repo.

## 🧱 How it's built

```
              you  ──►  your coding agent  (Claude Code · Codex · Gemini CLI)
                                │
                                │  vexp skill: how to run a quick, honest experiment
                                ▼
            ┌────────────────────── vexp  (framework) ──────────────────────┐
            │  sample ladder · runner · answer reuse · verdicts · records   │
            └───────────────┬───────────────────────────────┬───────────────┘
                            ▼                               ▼
              workspace  (your git repo)          storage  (per machine)
              benches · models · metrics          datasets · images
              frozen samples · experiments        every model answer
```

- **Framework**: generic, the same for everyone; it knows nothing about your project.
- **Workspace**: everything specific to your research (benchmarks, models, prompts, your own
  metrics and methods, experiment records), in a small git repo you own.
- **Storage**: the big files, on whichever machine runs the models: laptop, GPU server or shared disk.

Upgrade vexp without touching your project; move to a GPU server without changing your workflow.

## ⚡ Get started

Three commands, no GPU, no API key:

```bash
pip install git+https://github.com/BbiHH/vibe-experiment
vexp init my-lab --example && cd my-lab     # a workspace with a toy bench and two mock models
vexp skill --install                        # teach Claude Code, Codex and Gemini CLI how to use it
```

Now open `my-lab` in your agent and ask, in plain words:

> **You:** Does mock-b beat mock-a on the toy bench?

The agent runs a handful of commands (`freeze`, `run` on 32 samples, then 32 more, `compare`) and
shows you this, the real output of the toy example:

```
| | B right | B wrong |
|---|---|---|
| A right | 33 | 5 (lost) |
| A wrong | 22 (gained) | 4 |

acc A 59.4%  ->  acc B 85.9%   (Δ +26.6 pts)
exact McNemar p = 0.00151  ->  clear difference
```

Not *"85.9 vs 59.4"*, but **which samples flipped, and whether the difference is real.**

**Your own benchmark and model?** Ask for that too:

> **You:** Import MMLU-Pro from Hugging Face, and add our Qwen2.5-7B served at localhost:8000.

```
Agent:  vexp new-bench mmlu-pro --from hf:TIGER-Lab/MMLU-Pro --sample 500
        [vexp] importing TIGER-Lab/MMLU-Pro (config default, split test)
        imported 500 rows (0 images) to .../storage/datasets/mmlu-pro/test.jsonl
        wrote benches/mmlu-pro.toml with guesses: id_key=question_id, stratum_key=category,
              options_key=options, answer_key=answer, scorer=mcq_letter, balance_key=answer
        vexp new-model Qwen/Qwen2.5-7B-Instruct

        Before I freeze: the prompt is "{question} / Options / Answer with the option's letter only",
        scored by option letter, stratified by category (14 subjects). OK?
```

The agent shows you the settings that change results and freezes the ladder once you say yes.
A few minutes, once. vexp talks to any OpenAI-compatible endpoint, so serve the model with vLLM or
SGLang (or use a hosted API) first.

<details>
<summary>What those two files look like</summary>

```toml
# models/qwen2.5-7b-instruct.toml   (any OpenAI-compatible endpoint: vLLM, SGLang, LMDeploy, APIs)
kind = "openai"
base_url = "http://localhost:8000/v1"
model = "Qwen/Qwen2.5-7B-Instruct"
api_key_env = "MY_API_KEY"            # the variable's NAME; keys never go in files
temperature = 0.0
```

```toml
# benches/mybench.toml
data = "datasets/mybench/test.jsonl"  # under your storage, on whichever machine runs it
stratum_key = "category"              # keep category shares in every rung
group_key = "image_id"                # never split one image across rungs
balance_key = "answer"                # keep gold-letter shares (multiple choice)
image_key = "image"                   # multimodal: path(s) or URL(s); omit for text-only
scorer = "mcq_letter"                 # mcq_letter | mmmu_mcq | anls | llm_judge | ... | your plugin

[protocols.direct]
prompt = "{question}\n{options}\nAnswer with the option's letter."

[protocols.cot]
prompt = "{question}\n{options}\nThink step by step, then end with \"Answer: <letter>\"."
```

</details>

### Add it to your own project

**This repository is vexp's source code; you don't work inside it.** vexp is a tool your agent uses
inside *your* project, the way it uses pytest or git. Open your project in Claude Code, Codex or
Gemini CLI and paste:

> Set up vexp in this project without breaking anything. Install it with
> `pip install git+https://github.com/BbiHH/vibe-experiment`, run `vexp skill --install --dir .`,
> then read `vexp skill` and follow its setup mode for an existing project. Before writing anything,
> show me what `vexp init . --dry-run` would add. Keep every existing file, and reuse our data,
> frozen sample sets and evaluation code instead of rebuilding them.

The agent then works through it with you, asking before anything that changes results:

1. On a new git branch, it shows you the dry-run list and waits for your yes, then runs `vexp init .`.
2. It points vexp at what you already have: your data directory as storage, your JSONL as bench
   data, sample sets you already froze (adopted as they are, nothing re-drawn), your prompt and
   scoring code wrapped as a plugin that imports it.
3. It asks how your runs are done (decoding, baseline, budget, what counts as a result) and writes
   your answers into `AGENTS.md` as project rules, then a smoke run and `vexp doctor`.

**What stays untouched.** `vexp init` never overwrites a file: an existing `AGENTS.md` gets vexp's
core rules on top and keeps your text as the project rules (yours win where they are stricter);
`.gitignore`, `CLAUDE.md` and `GEMINI.md` gain a line or two. Nothing of yours is moved, renamed,
deleted or rewritten, and the agent commits only the files it added.

| what | where it lives |
|---|---|
| vexp, the tool | installed with pip (this repository is its source) |
| your benches, models, frozen samples, experiment records, `plugins/` | your project's git repo |
| datasets, images, model outputs | storage, on each machine (`[sites.*]` in `vexp.toml`) |

Then just ask your agent questions about your models, as in the toy example above. A GPU server is
one more `[sites.gpu]` entry; ask the agent to add it. Ask it, too, to pin the vexp version in your
project (e.g. `requirements.txt`) so every machine and collaborator runs the same one. Code only your
project needs stays in its `plugins/`; a feature every project would want is a pull request here.

## 💡 Why it works

Coding agents are great at software engineering, and that is exactly the problem: given a research
question, they build software. What they are missing is everything you meant but never said:

| When you say *"quickly check whether the new checkpoint is better"*, you also mean… | What your agent does instead |
|---|---|
| a few dozen representative questions are enough to start | runs everything, or 50 random questions |
| the same questions as last time, so results line up | draws new ones every session |
| reuse the data, prompt and parser we already have | writes new ones |
| don't pay twice for answers we already have | re-runs them |
| compare paired, and tell me whether the difference is real | reports two accuracies |
| write it down, so we can continue tomorrow | forgets it all |

**vexp hands your unspoken intent to your agent.** It is a plug-in, not a new tool to learn: a skill,
a small CLI and a workspace layout that strip the software engineering out of research experiments
and leave the research. And it changes how the same compute gets spent:

<p align="center">
<img src="docs/assets/hero.svg" width="820" alt="The compute of one full benchmark run buys 90 quick experiments">
</p>

<p align="center"><b>Test 90 ideas for the price of one benchmark run.</b></p>

### What vexp is not

- **Not a new harness.** It does not replace lm-eval, VLMEvalKit or OpenCompass. For the numbers in
  your paper, use them; vexp is the daily loop of quick checks before that.
- **Not a cage.** It does not limit what your model or your agent can do. When the research needs
  code (a new condition, a parser, a model wrapper), your agent still writes it, as a plugin in your
  workspace, and vexp runs it like any other.
- **Not a platform.** No server, no database, no account: one pip package with zero dependencies,
  and plain files in your own git repo.

## 🧰 Your bench, your metric

Public benchmarks rarely ask exactly your question. With vexp, **your own benchmark is a JSONL file
and your own metric is a Python function.** Everything else (the frozen ladder, the runner, output
reuse, paired verdicts, experiment cards) comes for free. Your agent writes ten lines, not a pipeline,
and spends its tokens on your question.

**Example: does our model really follow "reply with JSON only"?**

```jsonl
{"id": "j1", "category": "nested", "question": "Give the user's name and age as JSON: Ana is 31.", "keys": ["name", "age"]}
```

```toml
# benches/json-probe.toml
data = "datasets/json-probe/data.jsonl"   # the JSONL above, in your storage
stratum_key = "category"
answer_key = "keys"
scorer = "json_has_keys"

[protocols.direct]
prompt = "{question}\nReply with JSON only."
```

```python
# plugins/json_metrics.py
import json, re
from vexp import register_scorer

def _obj(response):
    m = re.search(r"\{.*\}", response, re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except ValueError:
        return None

@register_scorer("json_has_keys")
def json_has_keys(response, sample, spec):
    obj = _obj(response)
    if not isinstance(obj, dict):
        return {"parsed": None, "parse_status": "unparsed", "correct": 0}
    return {"parsed": sorted(obj), "parse_status": "ok", "correct": int(set(sample["keys"]) <= set(obj))}
```

```bash
vexp preview json-probe                     # see the prompts; the scorer self-check must pass
vexp confirm -b json-probe -m my-model --show   # the settings that change results, for your yes
vexp confirm -b json-probe -m my-model --said "looks right, go"
vexp freeze json-probe
vexp run -b json-probe -m my-model -s quick
```

Tomorrow you decide that extra keys should count as a failure? Add a `json_exact_keys` scorer, switch
`scorer` in the TOML and run the same command again: every existing output is re-scored, with
**zero model calls**. A new metric costs you a function, not a rerun.

A metric is any per-sample right/wrong rule: a regex, JSON validity, a length limit, a tool-call
format, unit tests on generated code, a call to your own checker. Inputs can be text or images, and
experimental conditions (hints, crops, system prompts) are protocols on the same frozen samples.

<sub>This exact example runs in the test suite: `tests/test_own_bench.py`.</sub>

## 💬 Just ask

Each of these is one sentence to your agent. Expand to see what it runs for you.

<details open>
<summary><b>"Is the new checkpoint actually better, or is it noise?"</b></summary>

```
Agent:  vexp run -b mmlu-pro -m ckpt-old,ckpt-new -s quick
        vexp compare mmlu-pro-direct-ckpt-old-quick mmlu-pro-direct-ckpt-new-quick
          -> +6.2 pts (4 gained, 2 lost), not distinguishable at this budget (go up the ladder)
        vexp run -b mmlu-pro -m ckpt-old,ckpt-new -s standard   # only the 32 new samples run
        vexp compare mmlu-pro-direct-ckpt-old-standard mmlu-pro-direct-ckpt-new-standard
          -> +12.5 pts (9 gained, 1 lost), McNemar p = 0.021, likely difference
        vexp table --bench mmlu-pro --by-stratum

Answer:  the new checkpoint is likely better (+12.5 pts on 64 paired samples).
Where:   7 of the 9 gains are math and physics; law and history did not move.
Next:    confirm once on the holdout? (needs your yes)
```
<sub>Illustrative session; the commands and verdict format are real.</sub>
</details>

<details>
<summary><b>"Did the fine-tune break anything?"</b></summary>

```bash
vexp run -b mmlu-pro,gsm8k,mmmu -m base,finetuned -s quick   # a regression sweep in one command
vexp table --split quick                                     # every accuracy with its 95% CI
vexp compare gsm8k-direct-base-quick gsm8k-direct-finetuned-quick
```
</details>

<details>
<summary><b>"Where exactly does it fail? Is it the model or the parser?"</b></summary>

```bash
vexp table --bench mmlu-pro --by-stratum
vexp cases mmlu-pro-direct-my-model-standard unparsed        # parser first
vexp cases mmlu-pro-direct-my-model-standard wrong --stratum math -n 10
# parser too strict? change the scorer in benches/mmlu-pro.toml, then:
vexp run -b mmlu-pro -m my-model -s standard                 # re-scored, zero model calls
```
</details>

<details>
<summary><b>"Is the model even looking at the image?" (multimodal sanity check)</b></summary>

A classic control: ask the same questions with the image removed. If accuracy barely drops, the
model is answering from text priors. The condition is three lines in your workspace:

```python
# plugins/controls.py
from vexp import register_protocol

@register_protocol("no_image")
def no_image(sample, prompt, spec):
    return prompt, {"images": []}        # same prompt, image withheld
```

```toml
# benches/mmmu.toml: one more condition on the same frozen samples
[protocols.blind]
prompt = "{question}\n{options}\nAnswer with the option's letter."
transform = "no_image"
```

```bash
vexp run -b mmmu -m my-vlm -p direct,blind -s standard
vexp compare mmmu-direct-my-vlm-standard mmmu-blind-my-vlm-standard
```
</details>

<details>
<summary><b>"Run it on the GPU server while I sleep."</b></summary>

```bash
vexp --on gpu --detach run -b mmlu-pro,mmmu -m my-model -s validation   # tmux on the server, with a log
vexp --on gpu wait <session>                                           # exit 3 = still running
vexp fetch gpu <run-id>                                                # results back for table / compare
```
</details>

<details>
<summary><b>"Write this up, and pick up where Codex left off yesterday."</b></summary>

```bash
vexp card "Is the new checkpoint better?" mmlu-pro-direct-ckpt-old-standard mmlu-pro-direct-ckpt-new-standard
# -> experiments/EXP-012-is-the-new-checkpoint-better.md: runs, paired verdicts, per-stratum deltas
#    and a line in experiments/INDEX.md
vexp log mmlu-pro-direct-ckpt-new-standard --append   # RUNLOG.md: command, commit, accuracy, checks
vexp doctor                                           # sites, data, manifests, models, rules: PASS / WARN / FAIL
```

Every agent reads the same `AGENTS.md`, `RUNLOG.md`, `HANDOFF.md` and `experiments/INDEX.md`, so
Claude, Codex, Gemini and you next week all continue from the same place.
</details>

Prefer typing? Every one of these works by hand: [docs/COMMANDS.md](docs/COMMANDS.md).

## 🤖 What the skill teaches your agent

- **Small first.** `smoke` to check the pipeline, `quick` to answer, climb only when the verdict says
  *"not distinguishable"*. Model outputs are reused, so a rung costs only its new samples.
- **Verdicts, not dumps.** It reads `clear difference` / `likely difference` /
  `not distinguishable at this budget`, and PASS / WARN / FAIL checks, instead of pages of logs.
- **Parser before model.** It looks at unparsed answers before blaming the model.
- **Frames before it runs.** "Try a shorter prompt" becomes a question, a paired comparison, a bench
  and a decision rule, shown to you in a few lines before anything runs, so the agent does not drift.
- **Your project's rules, in one place.** "Always temperature 0", "base-7b is the control", "ask me
  before 2000 API calls": say it once, the agent shows the line, writes it into the workspace's
  `AGENTS.md` on your yes, and every agent checks each run against it.
- **You decide what changes results, and it is enforced.** New benchmarks, prompts, scorers, judges,
  sample sizes and model settings run only after `vexp confirm` records your yes in your own words
  (or, in `tty` mode, only you can confirm, at a terminal). Routine runs don't ask again.
- **Honest by default.** Frozen samples, paired comparisons, the holdout used once, no tweaking the
  prompt until the treatment wins.
- **Reports in five lines**, then writes an experiment card and a log entry, so the next session
  starts where this one ended.

Read it yourself: `vexp skill`. Full rules: [docs/AGENT_PROTOCOL.md](docs/AGENT_PROTOCOL.md).

## 🎯 Why a 32-sample answer is worth trusting

A random `--limit 100` proves nothing. vexp's small sets are built to mean something:

- **Representative**: category shares (and answer-letter shares) kept in every rung; questions that
  share an image or passage stay together.
- **Frozen**: sample ids committed to git, so today and next week, you and your collaborator, compare
  the same samples.
- **Honest**: a 95% CI on every accuracy; paired comparisons that say *"not distinguishable"* when
  that's the truth.
- **Nested, with a holdout**: a rung costs only its new samples; a disjoint holdout confirms a finding
  once.

| rung | n | accuracy 95% CI | smallest paired Δ that can reach p<0.05 |
|---|---|---|---|
| quick | 32 | ±17.3 pts | 18.8 pts |
| standard | 64 | ±12.2 pts | 9.4 pts |
| validation | 128 | ±8.7 pts | 4.7 pts |

## ⚖️ How it compares

| | Eval harnesses<br><sub>lm-eval, lmms-eval, VLMEvalKit, OpenCompass</sub> | Notebook | Agent's own scripts | **vexp** |
|---|:-:|:-:|:-:|:-:|
| Set up a new experiment in minutes | ❌ | ✅ | ❌ | ✅ |
| Answer in minutes | ❌ | ✅ | ❌ | ✅ |
| Trustworthy on a small sample | ❌ | ❌ | ❌ | ✅ |
| Comparable next week | ✅ | ❌ | ❌ | ✅ |
| Cheap for an agent to drive | ❌ | ❌ | ❌ | ✅ |
| Official numbers for a paper | ✅ | ❌ | ❌ | ❌ use a harness |

vexp is the daily loop before the harness, not a replacement for it.

## ❓ FAQ

<details>
<summary><b>Isn't 32 samples too few?</b></summary>

To estimate a benchmark score precisely, yes, and vexp prints the CI on every number. To diagnose,
it is often enough: a broken change, a parser bug or a large effect shows up at 32, and a wrong answer
on a sample is a fact at any size. When the verdict is "not distinguishable", climb a rung and pay
only for the new samples.
</details>

<details>
<summary><b>Do I need a coding agent?</b></summary>

No. Every verb works by hand. The design is what makes it cheap for an agent, but it is just as quick
for a person.
</details>

<details>
<summary><b>Which agents does the skill work with?</b></summary>

Claude Code (`~/.claude/skills`), Codex and Gemini CLI (`~/.agents/skills`). Use `--dir .` to install
it into one project only. Any other agent can read `vexp skill` or the workspace's `AGENTS.md`.
</details>

<details>
<summary><b>What kinds of answers can it score?</b></summary>

Multiple choice (`mcq_letter`: the gold may be a letter, `(C)`, an index or the option's text), exact
match and numeric answers are built in, plus the official parsers of MMLU-Pro, MMMU and MathVista,
ANLS for document VQA, and an LLM judge for open-ended answers (`scorer = "llm_judge"`, verdicts
cached). Anything else is a scorer plugin of a few lines.
</details>

<details>
<summary><b>Does it work for multimodal models?</b></summary>

Yes. Set `image_key` in the bench spec: local images are sent inline and URLs passed through, to any
OpenAI-compatible endpoint. Crops, masks and other visual conditions are protocol plugins.
</details>

<details>
<summary><b>How is this different from tinyBenchmarks and other subset methods?</b></summary>

Those pick items using many models' past results to estimate the full score. vexp uses only dataset
labels, so it works on a benchmark released yesterday or one you built yourself, and it is designed
for diagnosis and paired comparison. See [docs/COMPARISON.md](docs/COMPARISON.md).
</details>

<details>
<summary><b>Where does my data go?</b></summary>

Nowhere new. Datasets, weights and runs stay on your machines; the workspace repo holds only configs,
sample ids and logs. vexp stores no benchmark data.
</details>

## 🗺️ Roadmap

**v0.1 is early and improves in the open.** Working and tested today: Hugging Face import, freeze →
run → check → compare → cases → card / log, output reuse and free re-scoring, text and image inputs,
plugins, remote sites, the agent skill. Next, aimed at making setup even shorter:

- [x] an agent skill for Claude Code, Codex and Gemini CLI (`vexp skill --install`)
- [x] import a Hugging Face benchmark in one command (`vexp new-bench x --from hf:org/ds`)
- [x] experiment cards and an experiment index (`vexp card`)
- [x] change the parser without calling the model again
- [ ] shareable bench recipes: someone already set up MMMU, so you don't have to
- [ ] `--json` and a quiet mode on every verb
- [ ] **personal probe sets**: your own prompts, growing from the failures you find
- [x] LLM-judge scorer with a verdict cache, official parsers for MMLU-Pro / MMMU / MathVista / ANLS
- [ ] model-server start/stop within a GPU budget
- [ ] a measured comparison of the same agent with and without vexp (tokens, time, correctness)

More in [docs/ROADMAP.md](docs/ROADMAP.md).

<div align="center">

**If vexp saves you one full benchmark run, give it a ⭐ and tell a labmate.**

Ideas, issues and PRs are very welcome.

</div>

---

<sub>

**Docs:** [Methodology](docs/METHODOLOGY.md) · [Agent protocol](docs/AGENT_PROTOCOL.md) · [Architecture](docs/ARCHITECTURE.md) · [Commands](docs/COMMANDS.md) · [Adding a bench](docs/ADDING_A_BENCH.md) · [Comparison](docs/COMPARISON.md) · [Roadmap](docs/ROADMAP.md)

**License:** MIT. Benchmarks keep their own licenses; vibe-experiment stores sample ids and your configs, never benchmark data.

**Changelog:** 0.4.0: size-named ladder rungs. `budgets = [4, 64, 256, 512]` gives rungs `n4` ... `n512` with the aliases smoke / quick / standard / validation by rank, accepted wherever a split is taken (one run id per rung); confirmation and `[phases]` gating go by rank. Size-named rungs are capped at pool minus holdout (rung policy `rungs_v2`) and shown as `all (N)` when capped; capped rungs resolve to one run. `vexp freeze --extend` writes a new manifest version (`extend_v1`: old samples stay the prefix of the new rungs, new draws only from the untouched rest with the bench's strata / balance / groups, holdout copied, parent recorded); version directories are never modified. run.json records split name, alias, size, capped, label and manifest version. Named budgets (the default) keep their names, ladders and run ids.

0.5.0: results index. `vexp index` keeps `<storage>/results.sqlite`, a derived, rebuildable index of the run records (incremental; run directories stay the source of truth); `vexp query` runs one read-only SQL query on it (views `latest`, `leaderboard`, `flips`; `mcnemar()`). `vexp table` reads it and now shows only the last finished run per bench, protocol, model, split and manifest version (`--all` for every run), with optional columns for means of per-sample counts (`--metrics`, `[table] metrics`). No metric, ladder or run-id change.

0.7.0: built-in `vllm` serving backend (`[queue] serving = "vllm"`): replicas of `vllm serve` per serving group in tmux on 127.0.0.1, free ports, ready from `/v1/models`, round robin over replicas, `down` stops only its own sessions; server settings only from `[serve]` (mapped keys, unknown keys refused, `args` passthrough, optional `vllm_version` pin), executable and environment only from `[sites.<site>.vllm]`. Script jobs: `vexp queue add --script PATH --gpus N -- ARGS` runs a committed, git-tracked workspace script in the queue with `CUDA_VISIBLE_DEVICES` from idle GPUs within `gpu_limit` (exit 0 = done; path, commit, blob and args recorded). Plugin options: `@register_model_kind(name, identity_keys=(...))` (a kind's output-changing keys join the model identity when set), a model's `trace` dict kept as `model_trace` in predictions (also on reuse), `@register_scorer(name, uses_judge=True)` (preview skips the self-check). Off unless used; no metric, ladder or run-id change.

0.6.1: `vexp assets add` downloads into `<shared>/.incoming` and renames into place; no copy in the workspace's storage, files read-only. No metric, ladder or run-id change.

0.6.0: shared assets. `vexp assets add --hf <org>/<repo> --kind dataset|model` downloads a Hub repo as published at a pinned commit (standard library, resumable, every file checked against the Hub's LFS sha256 or git blob id), hard-links it into a site's add-only shared root (`shared = ...` in `[sites.<name>]`), makes the new directories read-only, writes a sha256 list and registers it in `<shared>/ASSETS.json`; `vexp assets ls` / `check [--full]`. Off without `shared`; no metric, ladder or run-id change.

0.4.2: `vexp adopt`: after a model gets a `[serve]` table, its earlier runs count for the new identity (outputs reused) when the serving backend vouches run by run (`verify_adopt`) and the researcher confirms; recorded in `<storage>/adopted.toml`. No run-id change.

0.3.0: serving groups in the job queue. A model spec's `[serve]` table (served `weights` + every server-side setting) defines its serving group: jobs share a service only when `[serve]` is equal (not by model name). With `[queue] serving = "<backend>"` (`@register_serving`: `up` / `ready` / `down` / optional `idle_gpus`; vexp ships no server code) the daemon starts a group's service when its jobs are due, passes jobs its endpoint, stops it when no job needs it, and splits the site's `gpu_limit` equally across groups with work, on idle GPUs only, re-splitting by draining (never interrupting running jobs). `[queue] per_gpu_concurrency` gives each service an in-flight request budget (per GPU x its GPUs) shared by all its running jobs through cross-process slots; a lone job may use all of it. Run identity: `[serve]` joins the model identity (server settings change outputs), so only specs that add `[serve]` get new run ids; every other run id is unchanged. `like` merges `[serve]` key by key. Retries: a failed try goes back behind every fresh queued job after a growing delay (`[queue] max_attempts` = 3, `retry_delay_s` = 60, doubling); a circuit breaker pauses the queue after `breaker_failures` (3) failures in a row with the same error signature (`queue ls` shows why; `queue resume` clears it). A run that crashes with exit 1 is now a failure, not `done` (exit 1 counts as a check FAIL only when the run wrote its run.json).

0.2.0: job queue (`vexp queue`): batch runs on a site are jobs (one bench x protocol x model x split) run by a long-running daemon (`queue start` / `daemon`, `[queue] max_jobs`, site `gpu_limit` via `--gpus`), with `add` (same confirmation gate as `run`), `ls`, `show`, `skip`, `cancel` (one job, finished samples kept), `requeue` (resumes), `edit --priority`, `pause` / `resume`, `stop [--now]`, `log` (RUNLOG draft from queue events); `vexp wait <job>`; `@register_pre_job` hook (`[queue] pre_job`) for checking a model endpoint before a job. Store: `<storage>/queue/` (flock-guarded `state.json`, append-only `events.jsonl`, per-job logs). A run killed mid-append no longer breaks its resume (a truncated last line of `predictions.jsonl` is ignored). Core rules v4: batch runs on a compute site go through the queue; agents add, inspect, skip, cancel and requeue. No metric, ladder or run-id change.

0.1.0, first public version: agent skill (`vexp skill`), Hugging Face import (`new-bench --from`), experiment cards (`vexp card`), model-output reuse by input with re-scoring, `mcq_letter` accepts `(C)` / index / option-text golds and `options_key`, ladders (`ladder_v1`, `ladder_v2` with answer balancing), freeze / verify, reuse across rungs, protocols and plugins, OpenAI-compatible (text + images) and mock models, resumable runs, checks, paired comparison with exact McNemar, `--on <site>` ssh gateway, versioned agent rules (core rules v2: framework / workspace isolation, enforced confirmation, framing). Workspace contract: `vexp confirm` (record / tty / off) with `confirmed.toml` and `DECISIONS.md`, optional `[phases]` and `vexp gate`, `[plans]` and `run --plan`, `vexp prepare` (`@register_prepare`), `vexp preview`, `vexp manual` and `[method]`. Runner: `run_id_v2` (only what changes outputs: provenance, docs, other protocols and sampling parameters no longer change run ids; outputs are reused by input, so the new ids cost no model calls), the gold answer and `private_keys` never reach the model, automatic retries with recorded attempts, a per-run lock, workspace commit in run.json, `run --dry-run`. Extracted from binbench: official scorers (`mmlupro_regex`, `mmmu_mcq`, `mathvista`, `anls`), `llm_judge` with a verdict cache (the judge model's identity joins the run-identity hash only for benches with a `[judge]`; every other run id is unchanged), `max_per_group` (applied before the ladder is drawn; recorded in `report.json`), multi-file `data`, model `like`, cluster-bootstrap CI in `compare`, `empty_output` check. Fixes before release: `vexp freeze` now uses a bench's own `seed` (before, only `--seed` and `defaults.seed` counted, although `vexp confirm --show` displayed the bench value: benches that set `seed` get a different ladder when re-frozen); answer-bias check compares numbers by value; `vexp preview` fails a prompt that shows the gold answer; `vexp card` refuses smoke runs and notes unconfirmed ones; freeze warns on small data; `run --dry-run` names data changed after freeze. Core rules v3: every rule for running a project's experiments lives in the Project rules section of the workspace's `AGENTS.md` (agents write a lasting rule there on the researcher's yes and check each run against it; a project rule can tighten, never loosen, the core rules); a guided Experiment rules section in the template; `vexp rules --update` refreshes the core block and keeps project rules; `vexp doctor` reminds while project rules are empty.

</sub>
