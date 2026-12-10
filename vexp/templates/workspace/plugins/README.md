# plugins/

Every `*.py` here is imported by `vexp` before each command. Use it for workspace-specific
scorers, protocols (input conditions) and model kinds — including methods you have not published.

```python
from vexp import register_scorer, register_protocol, register_model_kind

@register_scorer("my_scorer")
def my_scorer(response, sample, spec):
    ...
    return {"parsed": p, "parse_status": "ok" if p is not None else "unparsed", "correct": int(p == sample["answer"])}

@register_protocol("with_hint")
def with_hint(sample, prompt, protocol_spec):
    return prompt + "\nHint: " + sample["hint"], {}

@register_model_kind("my_local")
def my_local(spec):
    model = load(spec["path"])
    return lambda prompt, extra: {"text": model.generate(prompt)}
```
