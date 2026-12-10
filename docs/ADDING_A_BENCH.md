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
   | `data` | path relative to the site's storage (or absolute) |
   | `id_key` | field that becomes `sample_id` (must be unique) |
   | `stratum_key` | field whose shares every budget keeps (task type, difficulty, source); empty = none |
   | `group_key` | field whose groups are never split (image, passage, a question's rotations); empty = none |
   | `balance_key` | `answer` for multiple choice: keep gold-letter shares in every budget |
   | `answer_key` | gold answer field (for `mcq_letter`: a letter, `(C)`, a 0-based index or the option's text) |
   | `options_key` | list field rendered by `{options}` as A./B./...; default `options` |
   | `image_key` | multimodal: field holding an image path (relative to storage) or URL, or a list of them; omit for text-only |
   | `scorer` | `mcq_letter`, `exact_match`, `numeric`, or a plugin |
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

## Scorers

A scorer returns `{"parsed", "parse_status", "correct"}`. It never guesses: no extractable answer means
`unparsed`, scored wrong and counted separately (where an official script picks a random option,
record `unparsed` instead and note the deviation).
