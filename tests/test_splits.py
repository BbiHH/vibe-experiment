from collections import Counter

from vexp import splits
from vexp.scaffold import toy_dataset

BUDGETS = {"smoke": 4, "quick": 32, "standard": 64, "validation": 128}


def pool():
    return [{**r, "sample_id": r["id"]} for r in toy_dataset()]


def test_nested_and_deterministic():
    a, _ = splits.make_ladder(pool(), BUDGETS, 64, seed=0, stratum_key="category")
    b, _ = splits.make_ladder(pool(), BUDGETS, 64, seed=0, stratum_key="category")
    assert a == b
    assert splits.check_ladder(a) == []
    ids = lambda s: [r["sample_id"] for r in a[s]]
    assert ids("standard")[:32] == ids("quick")
    assert len(a["full"]) == 400


def test_seed_changes_order():
    a, _ = splits.make_ladder(pool(), BUDGETS, 64, seed=0, stratum_key="category")
    b, _ = splits.make_ladder(pool(), BUDGETS, 64, seed=1, stratum_key="category")
    assert [r["sample_id"] for r in a["quick"]] != [r["sample_id"] for r in b["quick"]]


def test_strata_proportional_in_every_prefix():
    p = pool()
    share = {k: v / len(p) for k, v in Counter(r["category"] for r in p).items()}
    out, _ = splits.make_ladder(p, BUDGETS, 0, seed=3, stratum_key="category")
    for name, n in BUDGETS.items():
        c = Counter(r["stratum"] for r in out[name])
        for k, s in share.items():
            assert abs(c[k] - s * n) <= 1.0 + 1e-9, (name, k, c[k], s * n)


def test_balance_key_keeps_answer_shares():
    p = pool()
    gold = {k: v / len(p) for k, v in Counter(r["answer"] for r in p).items()}
    out, rep = splits.make_ladder(p, BUDGETS, 0, seed=0, stratum_key="category", balance_key="answer")
    assert rep["algorithm"] == "ladder_v2"
    by_id = {r["sample_id"]: r for r in p}
    c = Counter(by_id[r["sample_id"]]["answer"] for r in out["quick"])
    for k, s in gold.items():
        assert abs(c[k] - s * 32) <= 2.5
    assert splits.check_ladder(out) == []


def test_groups_never_split_and_holdout_disjoint():
    p = pool()
    for i, r in enumerate(p):
        r["img"] = f"img-{i // 3}"  # 3 questions per image
    out, _ = splits.make_ladder(p, BUDGETS, 60, seed=0, stratum_key="category", group_key="img")
    assert splits.check_ladder(out) == []
    top = {r["group"] for r in out["validation"]}
    assert not top & {r["group"] for r in out["holdout"]}


def test_shortfall_reported_not_resampled():
    p = pool()[:50]
    out, rep = splits.make_ladder(p, BUDGETS, 10, seed=0, stratum_key="category")
    assert len(out["validation"]) == 50 and rep["splits"]["validation"]["shortfall"] == 78
    assert len({r["sample_id"] for r in out["validation"]}) == 50


def test_bad_budget_order():
    import pytest
    with pytest.raises(ValueError):
        splits.make_ladder(pool(), {"smoke": 10, "quick": 5}, 0, seed=0)
