"""Built-in scorers. Every scorer is `fn(response: str, sample: dict, spec: dict) -> dict` with keys
`parsed` (the extracted answer or None), `parse_status` ("ok" | "unparsed") and `correct` (1 | 0).

No scorer ever guesses: a response with no extractable answer is `unparsed`, scored wrong and
counted separately (`vexp check` warns when the rate is high). When you port an official scorer,
cite its file and commit in the docstring.
"""
from __future__ import annotations

import re

from .registry import register_scorer


def _out(parsed, correct) -> dict:
    return {"parsed": parsed, "parse_status": "ok" if parsed is not None else "unparsed",
            "correct": int(bool(correct)) if parsed is not None else 0}


def _gold(sample: dict, spec: dict):
    return sample.get(spec.get("answer_key", "answer"))


_LETTER_PATTERNS = [
    r"<answer>\s*\(?([A-Z])\)?\s*</answer>",
    r"[Aa]nswer\s*(?:is)?\s*[:：]?\s*\(?([A-Z])\)?\b",
    r"^\s*\(?([A-Z])\)?\s*[.)]?\s*$",
]


def _gold_letter(sample: dict, spec: dict) -> str:
    """The gold answer as an option letter: "C", "(C)", "C." -> "C"; a 0-based int index -> its
    letter; option text equal to one option -> that option's letter."""
    g = _gold(sample, spec)
    opts = sample.get(spec.get("options_key") or "options") or []
    if isinstance(g, int) and not isinstance(g, bool) and 0 <= g < len(opts):
        return chr(65 + g)
    m = re.fullmatch(r"\s*\(?([A-Za-z])\)?[.:]?\s*", str(g))
    if m:
        return m.group(1).upper()
    norm = [_norm(o) for o in opts]
    return chr(65 + norm.index(_norm(g))) if _norm(g) in norm else str(g).strip().upper()


@register_scorer("mcq_letter")
def mcq_letter(response: str, sample: dict, spec: dict) -> dict:
    """Strict option-letter parser: an <answer> tag, then "Answer: X", then a reply that is only a
    letter. Letters outside the sample's options are rejected (unparsed). The gold may be a letter
    ("C", "(C)"), a 0-based index or the text of one option (see `_gold_letter`)."""
    text = (response or "").strip()
    n_opt = len(sample.get(spec.get("options_key") or "options") or []) or 26
    valid = {chr(65 + i) for i in range(n_opt)}
    for pat in _LETTER_PATTERNS:
        m = re.search(pat, text, re.MULTILINE)
        if m and m.group(1) in valid:
            p = m.group(1)
            gold = _gold_letter(sample, spec)
            return {**_out(p, p == gold), "gold_norm": gold}
    return {**_out(None, False), "gold_norm": _gold_letter(sample, spec)}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s).strip().lower().rstrip("."))


@register_scorer("exact_match")
def exact_match(response: str, sample: dict, spec: dict) -> dict:
    """Case/whitespace-insensitive exact match on the <answer> span if present, else the reply."""
    text = response or ""
    m = re.findall(r"<answer>(.*?)</answer>", text, re.DOTALL)
    span = m[-1] if m else text
    if not span.strip():
        return _out(None, False)
    golds = _gold(sample, spec)
    golds = golds if isinstance(golds, list) else [golds]
    return _out(span.strip(), any(_norm(span) == _norm(g) for g in golds))


@register_scorer("numeric")
def numeric(response: str, sample: dict, spec: dict) -> dict:
    """Last number in the <answer> span (or the reply); equal within `tolerance` (default 1e-6)."""
    text = response or ""
    m = re.findall(r"<answer>(.*?)</answer>", text, re.DOTALL)
    span = m[-1] if m else text
    nums = re.findall(r"-?\d+(?:,\d{3})*(?:\.\d+)?", span)
    if not nums:
        return _out(None, False)
    p = float(nums[-1].replace(",", ""))
    tol = float(spec.get("tolerance", 1e-6))
    return _out(p, abs(p - float(_gold(sample, spec))) <= tol)
