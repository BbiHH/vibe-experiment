![vexp, an evaluation plug-in for Claude Code, Codex, and Gemini CLI, with an illustrated terminal showing a paired model comparison](docs/assets/readme-cover.webp)

*Cover illustration. The [Quickstart](#quickstart) shows the runnable commands and actual demo results.*

# A research workflow for coding agents

**vibe-experiment** gives your coding agent a repeatable way to answer questions about LLMs
and vision-language models. Set up your own benchmarks, prompts, and scoring rules once.
Then ask Claude Code, Codex, or Gemini CLI whether a checkpoint helped, a shorter prompt
hurt, or a model relies on the image.

The skill guides the agent from question to experiment. The `vexp` CLI runs it in your workspace,
checks the results, and saves the comparison and changed cases in an experiment card that
you or another agent can pick up later.

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Zero runtime dependencies](https://img.shields.io/badge/runtime%20dependencies-0-brightgreen)
![MIT license](https://img.shields.io/badge/license-MIT-green)

[Quickstart](#quickstart) · [Agent workflow](#how-the-agent-runs-an-experiment) · [Bring your own benchmark](#bring-your-own-benchmark) · [Documentation](#documentation) · [中文](README.zh-CN.md)

## Quickstart

The example workspace comes with a toy benchmark and two mock models. It runs locally without a GPU
or an API key.

```bash
python -m pip install git+https://github.com/BbiHH/vibe-experiment
vexp init my-lab --example
cd my-lab
vexp skill --install --dir .
```

Use this prompt in a new agent session in `my-lab`.

> Does `mock-b` beat `mock-a` on the toy benchmark? Start with `quick` and move up to
> `standard` if the comparison is inconclusive.

Here are the results from the bundled demo. Both models see the same questions in each run.

| Frozen samples | `mock-a` | `mock-b` | B gained / lost | Exact McNemar p | Verdict |
| --- | ---: | ---: | ---: | ---: | --- |
| 32 (`quick`) | 65.6% | 84.4% | 9 / 3 | 0.146 | Not distinguishable at this budget |
| 64 (`standard`) | 59.4% | 85.9% | 22 / 5 | 0.00151 | Clear difference |

At 64 samples, B gains **26.6 percentage points**. The second run reuses the first 32 model
outputs per model and evaluates only the next 32.

<details>
<summary>Run the demo from the terminal</summary>

Run these commands from a fresh example workspace.

```bash
vexp freeze toy
vexp run -b toy -m mock-a,mock-b -s quick
vexp compare mock-a-quick mock-b-quick

vexp run -b toy -m mock-a,mock-b -s standard
vexp compare mock-a-standard mock-b-standard
vexp card "Does mock-b beat mock-a on the toy benchmark?" mock-a-standard mock-b-standard
```

The card records the runs, checks, paired verdict, and a per-category breakdown in `experiments/`.

</details>

## How the agent runs an experiment

1. **Frame the question.** The skill asks the agent to specify a baseline, what will change,
   and how to score the result. The agent reads the project's rules and uses `vexp confirm`
   to record your approval of result-changing settings before runs above `smoke`.
2. **Start small and reuse outputs.** `vexp freeze` writes nested sample manifests to the
   workspace. The default ladder targets 4 (`smoke`), 32 (`quick`), 64 (`standard`), and
   128 (`validation`) samples, plus a separate holdout. Expanding the sample size or changing
   a scorer reuses cached outputs for the same model and input.
3. **Inspect and record the evidence.** `vexp check` checks coverage and parsing. `vexp compare`
   reports which cases improved or regressed on the common scored samples and gives a verdict
   based on the exact McNemar test. `vexp cases` opens individual answers, and `vexp card` saves
   the comparison for the next session.

Small splits are useful for diagnosing failures and finding large effects. Use the disjoint
holdout to confirm a promising change and the full official protocol for scores you plan
to publish. [Sampling and statistical details](docs/METHODOLOGY.md)

## Bring your own benchmark

Build a set of benchmarks around your research questions. Import a Hugging Face dataset with
`vexp new-bench --from` or start with your own JSONL probe set. A benchmark spec defines the
prompt, data fields, and scorer. Store alternate prompts or input conditions as named **protocols**
to compare them on the same samples.

- **Models** can use OpenAI-compatible endpoints such as vLLM, SGLang, or a hosted API.
- **Scorers** include multiple choice, exact match, numeric, ANLS, and an LLM judge. Register a
  Python function for a custom metric.
- **Multimodal conditions** can send one or more images. Use a protocol plugin to test a crop,
  mask, or the same question with the image withheld.

The workspace keeps benchmark and model specs, sample manifests, and experiment records in
plain files. Datasets and predictions live in storage on the run site. Use a local workspace
or [run on a configured GPU server over SSH](docs/ARCHITECTURE.md#sites).

<details>
<summary>Example custom scorer for a JSON probe</summary>

This probe checks whether the response contains a JSON object with the required keys.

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
vexp preview json-probe                       # inspect rendered prompts
vexp confirm -b json-probe -m my-model --show  # review the evaluation settings
vexp confirm -b json-probe -m my-model --said "looks right, go"
vexp freeze json-probe
vexp run -b json-probe -m my-model -s quick
```

The preview can warn that its generic replies do not match this JSON scorer. Inspect a smoke
run to check it against actual model responses.

To require an exact set of keys, register a stricter scorer and update the benchmark spec.
After confirming the change, rerun the same command to score the cached answers with the new rule.

</details>

## Documentation

| I want to… | Read |
| --- | --- |
| Run a command or inspect its output | [Command reference](docs/COMMANDS.md) |
| Set up a benchmark, scoring rule, or model | [Adding a benchmark](docs/ADDING_A_BENCH.md) |
| See how the agent scopes and records an experiment | [Agent protocol](docs/AGENT_PROTOCOL.md) |
| Understand the sample ladder and verdicts | [Methodology](docs/METHODOLOGY.md) |
| Understand workspace and storage layout | [Architecture](docs/ARCHITECTURE.md) |
| See how vexp fits alongside evaluation tools | [Comparison](docs/COMPARISON.md) |

## Contributing

Issues and pull requests are welcome. See the [roadmap](docs/ROADMAP.md) for planned work and
the [contributor rules](AGENTS.md) for development conventions.

vibe-experiment is released under the [MIT License](LICENSE). Imported benchmarks retain their
own licenses.

[Project logo (PNG)](docs/assets/vexp-logo.png)

<details>
<summary>Changelog</summary>

0.1.0, first public version: agent skill (`vexp skill`), Hugging Face import (`new-bench --from`), experiment cards (`vexp card`), model-output reuse by input with re-scoring, `mcq_letter` accepts `(C)` / index / option-text golds and `options_key`, ladders (`ladder_v1`, `ladder_v2` with answer balancing), freeze / verify, reuse across rungs, protocols and plugins, OpenAI-compatible (text + images) and mock models, resumable runs, checks, paired comparison with exact McNemar, `--on <site>` ssh gateway, versioned agent rules (core rules v2: framework / workspace isolation, enforced confirmation, framing). Workspace contract: `vexp confirm` (record / tty / off) with `confirmed.toml` and `DECISIONS.md`, optional `[phases]` and `vexp gate`, `[plans]` and `run --plan`, `vexp prepare` (`@register_prepare`), `vexp preview`, `vexp manual` and `[method]`. Runner: `run_id_v2` (only what changes outputs: provenance, docs, other protocols and sampling parameters no longer change run ids; outputs are reused by input, so the new ids cost no model calls), the gold answer and `private_keys` never reach the model, automatic retries with recorded attempts, a per-run lock, workspace commit in run.json, `run --dry-run`. Extracted from binbench: official scorers (`mmlupro_regex`, `mmmu_mcq`, `mathvista`, `anls`), `llm_judge` with a verdict cache (the judge model's identity joins the run-identity hash only for benches with a `[judge]`; every other run id is unchanged), `max_per_group` (applied before the ladder is drawn; recorded in `report.json`), multi-file `data`, model `like`, cluster-bootstrap CI in `compare`, `empty_output` check. Fixes before release: `vexp freeze` now uses a bench's own `seed` (before, only `--seed` and `defaults.seed` counted, although `vexp confirm --show` displayed the bench value: benches that set `seed` get a different ladder when re-frozen); answer-bias check compares numbers by value; `vexp preview` fails a prompt that shows the gold answer; `vexp card` refuses smoke runs and notes unconfirmed ones; freeze warns on small data; `run --dry-run` names data changed after freeze. Core rules v3: every rule for running a project's experiments lives in the Project rules section of the workspace's `AGENTS.md` (agents write a lasting rule there on the researcher's yes and check each run against it; a project rule can tighten, never loosen, the core rules); a guided Experiment rules section in the template; `vexp rules --update` refreshes the core block and keeps project rules; `vexp doctor` reminds while project rules are empty.

</details>
