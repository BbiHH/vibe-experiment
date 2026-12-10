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


# ---------------------------------------------------------------- official parsers of public benchmarks
# Ported from binbench minibench/scorers.py @7320e2a, which ported them from the upstream files cited
# in each docstring. Upstream random-choice fallbacks are removed: no answer -> `unparsed`.

def _options_of(sample: dict, spec: dict) -> list:
    return list(sample.get(spec.get("options_key") or "options") or [])


@register_scorer("mmlupro_regex")
def mmlupro_regex(response: str, sample: dict, spec: dict) -> dict:
    """MMLU-Pro's official extraction, verbatim regexes: TIGER-AI-Lab/MMLU-Pro
    evaluate_from_local.py @f418b116 (extract_answer / extract_again / extract_final); the upstream
    random fallback is removed. Gold as in `mcq_letter` (letter, index or option text)."""
    text = response or ""
    m = (re.search(r"answer is \(?([A-J])\)?", text) or re.search(r".*[aA]nswer:\s*([A-J])", text))
    p = m.group(1) if m else None
    if p is None:
        m = re.search(r"\b[A-J]\b(?!.*\b[A-J]\b)", text, re.DOTALL)
        p = m.group(0) if m else None
    gold = _gold_letter(sample, spec)
    return {**_out(p, p == gold), "gold_norm": gold}


def mmmu_parse_mcq(response: str, all_choices: list[str], index2ans: dict[str, str]) -> str | None:
    """MMMU-Benchmark/MMMU mmmu/utils/eval_utils.py @b26bdefc parse_multi_choice_response, ported;
    the upstream random.choice fallback returns None instead."""
    for char in [",", ".", "!", "?", ";", ":", "'"]:
        response = response.strip(char)
    response = " " + response + " "
    index_ans, ans_with_brack, candidates = True, False, []
    for choice in all_choices:
        if f"({choice})" in response:
            candidates.append(choice)
            ans_with_brack = True
    if not candidates:
        for choice in all_choices:
            if f" {choice} " in response:
                candidates.append(choice)
    if not candidates and len(response.split()) > 5:
        for index, ans in index2ans.items():
            if ans.lower() in response.lower():
                candidates.append(index)
                index_ans = False
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    if index_ans:
        pat = "({})" if ans_with_brack else " {} "
        starts = [response.rfind(pat.format(c)) for c in candidates]
    else:
        starts = [response.lower().rfind(index2ans[c].lower()) for c in candidates]
    return candidates[max(range(len(starts)), key=lambda i: (starts[i], -i))]


@register_scorer("mmmu_mcq")
def mmmu_mcq(response: str, sample: dict, spec: dict) -> dict:
    """MMMU's official multiple-choice parser (see `mmmu_parse_mcq`): letters in parentheses, then bare
    letters, then (long replies only) option text. Options come from `options_key`, lettered A, B, ..."""
    opts = _options_of(sample, spec)
    letters = [chr(65 + i) for i in range(len(opts))]
    p = mmmu_parse_mcq(response or "", letters, dict(zip(letters, map(str, opts)))) if response else None
    gold = _gold_letter(sample, spec)
    return {**_out(p, p == gold), "gold_norm": gold}


def _levenshtein(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def anls_value(pred: str, answers: list[str], threshold: float = 0.5) -> float:
    """ANLS (RRC, tau 0.5): lmms-eval lmms_eval/api/metrics.py anls @4be7ee0e (= Qwen-VL
    infographicsvqa_eval.py), ported."""
    values = []
    for answer in answers:
        gt = " ".join(str(answer).strip().lower().split())
        det = " ".join(pred.strip().lower().split())
        length = max(len(str(answer).upper()), len(pred.upper()))
        values.append(0.0 if length == 0 else _levenshtein(gt, det) / length)
    v = 1 - min(values) if values else 0.0
    return v if v >= threshold else 0.0


@register_scorer("anls")
def anls(response: str, sample: dict, spec: dict) -> dict:
    """Document / infographic VQA. The whole reply is the prediction (as lmms-eval); the gold may be a
    string or a list of accepted answers. `score` = ANLS in [0, 1] (the official number, averaged as
    `mean_score`); `correct` = exact match after normalisation (ANLS == 1)."""
    text = (response or "").strip()
    if not text:
        return {**_out(None, False), "score": 0.0}
    golds = _gold(sample, spec)
    v = anls_value(text, [str(g) for g in (golds if isinstance(golds, list) else [golds])])
    return {**_out(text[:300], v == 1.0), "score": v}


def mathvista_normalize(extraction, choices, question_type, answer_type, precision):
    """lupantech/MathVista evaluation/calculate_score.py @24b14781 normalize_extracted_answer, ported."""
    if question_type == "multi_choice":
        extraction = str(extraction).strip()
        letter = re.findall(r"\(([a-zA-Z])\)", extraction)
        if letter:
            extraction = letter[0].upper()
        seq = [chr(ord("A") + i) for i in range(len(choices))]
        if extraction in seq:
            return choices[seq.index(extraction)]
        d = [_levenshtein(extraction, c) for c in choices]
        return choices[d.index(min(d))] if d else None
    try:
        if answer_type == "integer":
            return str(int(float(extraction)))
        if answer_type == "float":
            return str(round(float(extraction), int(precision or 0)))
    except (TypeError, ValueError):
        return None
    return str(extraction) if answer_type == "list" else None


@register_scorer("mathvista")
def mathvista(response: str, sample: dict, spec: dict) -> dict:
    """MathVista (AI4Math/MathVista fields: question_type, answer_type, precision, choices, answer).
    The answer span is the last <answer>...</answer>, else the whole reply; the official pipeline asks
    GPT to extract from long free replies, we do not: a long untagged multiple-choice reply is
    `unparsed`. Then MathVista's official normalisation and string equality."""
    text = response or ""
    tags = re.findall(r"<answer>(.*?)</answer>", text, re.DOTALL)
    span = tags[-1].strip() if tags else text.strip()
    if not span or (not tags and sample.get("question_type") == "multi_choice" and len(span.split()) > 3):
        return _out(None, False)
    norm = mathvista_normalize(span, sample.get("choices") or [], sample.get("question_type"),
                               sample.get("answer_type"), sample.get("precision"))
    return _out(norm, norm is not None and str(norm) == str(_gold(sample, spec)))
