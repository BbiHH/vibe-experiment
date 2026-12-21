"""Extension points. A workspace adds its own scorers, protocols and model kinds by dropping a
Python file into `<workspace>/plugins/`; every `*.py` there is imported once per command.

    # plugins/my_protocols.py
    from vexp import register_scorer, register_protocol, register_model_kind

    @register_protocol("crop_center")
    def crop_center(sample, prompt, spec):          # -> (prompt, extra inputs for the model)
        return prompt, {"images": [center_crop(sample["image"])]}

Keep unpublished methods in the workspace (private); the framework only defines the interface.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCORERS: dict = {}
PROTOCOLS: dict = {}
MODEL_KINDS: dict = {}
PREPARERS: dict = {}
PRE_JOB: dict = {}
SERVING: dict = {}
MODEL_IDENTITY: dict = {}   # model kind -> extra spec keys that change outputs (part of the model identity)
JUDGE_SCORERS: set = set()  # scorers that call a judge model (`vexp preview` skips their self-check)
_loaded: set = set()


BUILTIN: set = set()  # (kind, name) of what vexp itself registers


def _reg(table: dict, kind: str):
    def outer(name: str):
        def deco(fn):
            if name in table and table[name] is not fn:
                if (kind, name) in BUILTIN:
                    raise ValueError(f"{kind} {name!r} is built into vexp; register yours under another name "
                                     f"and select that name in the config")
                raise ValueError(f"{kind} {name!r} is already registered")
            table[name] = fn
            return fn
        return deco
    return outer


_register_scorer = _reg(SCORERS, "scorer")
register_protocol = _reg(PROTOCOLS, "protocol")
_register_model_kind = _reg(MODEL_KINDS, "model kind")


def register_scorer(name: str, uses_judge: bool = False):
    """`uses_judge=True`: the scorer calls a judge model, so `vexp preview` does not run it on gold answers."""
    def deco(fn):
        _register_scorer(name)(fn)
        (JUDGE_SCORERS.add if uses_judge else JUDGE_SCORERS.discard)(name)
        return fn
    return deco


def register_model_kind(name: str, identity_keys: tuple | list = ()):
    """`identity_keys`: spec keys of this kind that change outputs. Each one present in a spec joins the
    model identity (and so the run id); absent keys change nothing, so a kind without them keeps its ids."""
    def deco(fn):
        _register_model_kind(name)(fn)
        MODEL_IDENTITY[name] = tuple(identity_keys)
        return fn
    return deco
register_prepare = _reg(PREPARERS, "prepare step")  # fn(ws, spec, args) -> {"rows": n, "files": [...], ...}
register_serving = _reg(SERVING, "serving backend")  # fn(ws) -> object with up / ready / down (serving.py)
def register_builtin_serving(name: str):
    """vexp's own serving backends (vllm_serving.py): a plugin may not take their name."""
    def deco(fn):
        register_serving(name)(fn)
        BUILTIN.add(("serving backend", name))
        return fn
    return deco


register_pre_job = _reg(PRE_JOB, "pre-job hook")   # fn(ws, job) -> None; raise to fail the job (`[queue] pre_job`)


def load_plugins(workspace_root: Path) -> list[str]:
    d = Path(workspace_root) / "plugins"
    names = []
    if not d.is_dir():
        return names
    for f in sorted(d.glob("*.py")):
        key = str(f.resolve())
        names.append(f.stem)
        if key in _loaded:
            continue
        spec = importlib.util.spec_from_file_location(f"vexp_plugin_{f.stem}", f)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        _loaded.add(key)
    return names
