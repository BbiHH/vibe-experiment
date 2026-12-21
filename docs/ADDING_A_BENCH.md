# Adding a benchmark, a protocol, a model

## Benchmarks

1. Put the data in storage as JSONL, one sample per line, e.g.
   `<storage>/datasets/mybench/test.jsonl`:

   ```json
   {"id": "q-0001", "category": "counting", "image_id": "img-17", "image": "datasets/mybench/img/17.jpg", "question": "...", "options": ["3", "4", "5", "6"], "answer": "B"}
   ```

   Images referenced by a sample also live in storage. Set `image_key` and the model receives them
   (paths are sent inline as base64 data URLs; http(s) URLs are passed through; a list sends several
   images). Anything more (crops, masks, video frames) is a protocol plugin.
   Record where the data came from (URL, revision) in the spec's `[source]`.

2. `vexp new-bench mybench` writes `benches/mybench.toml`. For a Hugging Face dataset,
   `vexp new-bench mybench --from hf:<org>/<dataset>` downloads the rows and images into storage and
   pre-fills the keys below with guesses (step 1 is then done). Either way, check and fill in:

   | Key | Meaning |
   |---|---|
   | `data` | path relative to the site's storage (or absolute); a list of paths reads several parts as one bench (e.g. Easy / Medium / Hard) |
   | `id_key` | field that becomes `sample_id` (must be unique) |
   | `stratum_key` | field whose shares every budget keeps (task type, difficulty, source); empty = none |
   | `group_key` | field whose groups are never split (image, passage, a question's rotations); empty = none |
   | `max_per_group` | keep at most this many samples per group before drawing the ladder (one image with 30 questions would otherwise fill a rung) |
   | `balance_key` | `answer` for multiple choice: keep gold-letter shares in every budget |
   | `answer_key` | gold answer field (for `mcq_letter`: a letter, `(C)`, a 0-based index or the option's text) |
   | `options_key` | list field rendered by `{options}` as A./B./...; default `options` |
   | `image_key` | multimodal: field holding an image path (relative to storage) or URL, or a list of them; omit for text-only |
   | `scorer` | built in: `mcq_letter`, `exact_match`, `numeric`, `mmlupro_regex`, `mmmu_mcq`, `mathvista`, `anls`, `llm_judge` (see Scorers); or a plugin |
   | `budgets`, `holdout` | optional per-bench override of the workspace defaults |
   | `[protocols.<name>]` | `prompt` (Python format string over sample fields; `{options}` renders A./B./...), optional `system`, optional `transform` (a registered protocol plugin) |

3. `vexp freeze mybench`, check the stratum counts it prints, commit `manifests/mybench/`.
4. `vexp run -b mybench -m <model> -s smoke` and read the raw outputs (`vexp cases ... right` and
   `wrong`) before trusting the scorer.

**Align with the reference.** When a harness or the benchmark's own code defines the prompt or the
parser, copy it verbatim and cite it (repo, file, commit) in a comment in the spec or in the scorer's
docstring. Record every deliberate deviation.

## Protocols (controlled conditions)

A protocol is one input condition for the same frozen samples. Keep the samples fixed and vary one
thing:

```toml
[protocols.direct]
prompt = "{question}\nAnswer with the letter."

[protocols.blind]
prompt = "{question}\nAnswer with the letter."
transform = "no_image"            # registered in plugins/
```

```python
# plugins/controls.py
from vexp import register_protocol

@register_protocol("no_image")
def no_image(sample, prompt, spec):
    return prompt, {"images": []}   # same prompt, image withheld: is the model looking at all?
```

Then `vexp run -b mybench -m M -s quick -p direct,blind` and `vexp compare` the two runs.

## Models

`vexp new-model org/name` writes an OpenAI-compatible spec (vLLM, SGLang, LMDeploy, hosted APIs):

```toml
kind = "openai"
base_url = "http://localhost:8000/v1"
model = "org/name"
api_key_env = "MY_KEY"     # the variable's NAME; vibe-experiment refuses specs that contain a key
temperature = 0.0
max_tokens = 1024
```

A new checkpoint with the same settings is two lines; `like` copies another spec and overrides what you
set (chains are allowed, loops are refused):

```toml
# models/ckpt-1200.toml
like = "qwen2.5-7b-instruct"
model = "my-org/qwen2.5-7b-sft-ckpt-1200"
```

Settings that change outputs (`model`, `temperature`, `top_p`, `max_tokens`, `seed`, `system`) form
the model identity in the run id; transport settings (`base_url`, `timeout_s`) do not, so moving a
server does not orphan your runs.

Other model kinds go in a plugin:

```python
from vexp import register_model_kind

@register_model_kind("hf_local")
def hf_local(spec):
    pipe = load_pipeline(spec["path"])
    return lambda prompt, extra: {"text": pipe(prompt, max_new_tokens=spec.get("max_tokens", 512))}
```

A kind whose own spec keys change outputs names them: `@register_model_kind("routed",
identity_keys=("threshold", "mode"))`. Each of those keys that a spec sets joins the model identity, so
changing it gives a new run id (and needs `vexp confirm` again); a spec that sets none, and every kind
registered without `identity_keys`, keeps its run ids.

## Scorers

A scorer returns `{"parsed", "parse_status", "correct"}`. It never guesses: no extractable answer means
`unparsed`, scored wrong and counted separately (where an official script picks a random option,
record `unparsed` instead and note the deviation).

### Built-in scorers

| scorer | for | source |
|---|---|---|
| `mcq_letter` | multiple choice, strict letter parser | vexp |
| `exact_match` | short answers, case and whitespace insensitive; gold may be a list | vexp |
| `numeric` | last number, within `tolerance` | vexp |
| `mmlupro_regex` | MMLU-Pro | official regexes, TIGER-AI-Lab/MMLU-Pro `evaluate_from_local.py` @f418b116 |
| `mmmu_mcq` | MMMU-style multiple choice (letter, `(B)` or option text in long replies) | MMMU `eval_utils.py` @b26bdefc |
| `mathvista` | MathVista (`question_type`, `answer_type`, `precision`, `choices`) | MathVista `calculate_score.py` @24b14781 normalisation; no GPT extraction |
| `anls` | DocVQA / InfographicVQA; `score` = ANLS, reported as `mean_score` | lmms-eval `metrics.py` @4be7ee0e |
| `llm_judge` | open-ended answers no rule can check | your judge prompt (below) |

Upstream random-choice fallbacks are removed in every port: no answer is `unparsed`.

A scorer may also return `score` (a float in [0, 1], e.g. ANLS): runs then report its mean as
`mean_score` next to accuracy.

### LLM judge

The judge is an ordinary model spec; the bench says how to ask it:

```toml
scorer = "llm_judge"

[judge]
model = "deepseek-chat"                 # models/deepseek-chat.toml
system = "You grade answers."           # optional
prompt = """Question: {question}
Ground truth: {gold}
Prediction: {prediction}
Reply "Score: 1" if they match in meaning, else "Score: 0"."""
extract = "<answer>(.*?)</answer>"      # optional: no match -> unparsed, no judge call
verdict = 'score\s*[:：]\s*([01])'       # optional (default); last match, "1" = correct
```

- `{prediction}` is the extracted answer, `{gold}` the sample's answer; any other `{field}` comes from
  the sample. Copy an official judge prompt verbatim when one exists, and cite it.
- The `[judge]` block is part of the bench spec and the judge model's identity is part of the run id:
  a different judge never mixes with older runs.
- Every verdict is cached in `<storage>/judge_cache/`; re-scoring and climbing the ladder never pay for
  a verdict twice. `VEXP_JUDGE_OFFLINE=1` forbids new judge calls.
- If the judge is down or replies without a verdict, the sample is an error, not a score. The
  model's answer is kept, and re-running the same command re-scores it without calling the model.
