import math

from vexp import scorers, stats


def test_wilson_known_values():
    lo, hi = stats.wilson(5, 10)
    assert math.isclose(lo, 0.2366, abs_tol=1e-3) and math.isclose(hi, 0.7634, abs_tol=1e-3)
    assert stats.wilson(0, 0) == (0.0, 1.0)
    lo, hi = stats.wilson(10, 10)
    assert math.isclose(hi, 1.0) and lo > 0.69


def test_mcnemar_exact():
    assert stats.mcnemar(0, 0) == 1.0
    assert math.isclose(stats.mcnemar(6, 0), 2 / 64)          # 0.03125
    assert math.isclose(stats.mcnemar(5, 0), 2 / 32)          # 0.0625
    assert stats.mcnemar(3, 3) == 1.0
    assert stats.min_significant_flips() == 6


def test_halfwidth():
    assert math.isclose(stats.halfwidth(64), 1.96 * 0.5 / 8, rel_tol=1e-3)


S = {"options": ["1", "2", "3", "4"], "answer": "C"}


def test_mcq_letter():
    f = scorers.mcq_letter
    assert f("Answer: C", S, {})["correct"] == 1
    assert f("the answer is (B)", S, {})["parsed"] == "B"
    assert f("<answer>C</answer>", S, {})["correct"] == 1
    assert f("C", S, {})["correct"] == 1
    r = f("I think it might be 3", S, {})
    assert r["parse_status"] == "unparsed" and r["correct"] == 0
    assert f("Answer: F", S, {})["parse_status"] == "unparsed"  # not an option


def test_exact_and_numeric():
    assert scorers.exact_match("<answer> Paris. </answer>", {"answer": "paris"}, {})["correct"] == 1
    assert scorers.exact_match("", {"answer": "x"}, {})["parse_status"] == "unparsed"
    assert scorers.exact_match("b", {"answer": ["a", "B"]}, {})["correct"] == 1
    assert scorers.numeric("so it is 1,234.0", {"answer": 1234}, {})["correct"] == 1
    assert scorers.numeric("no number", {"answer": 1}, {})["parse_status"] == "unparsed"
