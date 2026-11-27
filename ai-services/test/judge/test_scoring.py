from judge.scoring import WEIGHTS, group_counts, score


def _g(**kw):
    return {name: {"passed": p, "total": t} for name, (p, t) in kw.items()}


def test_weights():
    assert WEIGHTS == {"basic": 40, "edge": 35, "large": 25}


def test_score_contract_example():
    groups = _g(sample=(2, 2), basic=(5, 5), edge=(7, 8), large=(2, 3))
    # 40 + 35*7/8 + 25*2/3 = 87.29 → 87 (hợp đồng ghi 88 là sai số)
    assert score(groups) == 87
    assert score(_g(sample=(2, 2), basic=(5, 5), edge=(8, 8), large=(3, 3))) == 100
    # chỉ sample / custom → không có nhóm ẩn
    assert score(_g(sample=(2, 2))) is None
    assert score(_g(sample=(1, 2), custom=(1, 1))) is None
    assert score({}) is None
    # thiếu nhóm large → chuẩn hoá theo trọng số các nhóm có
    assert score(_g(basic=(5, 5), edge=(0, 8))) == 53
    # nhóm total = 0 coi như không có
    assert score(_g(basic=(5, 5), edge=(0, 0), large=(0, 0))) == 100
    assert score(_g(basic=(0, 5), edge=(8, 8), large=(3, 3))) == 60
    assert score(_g(basic=(0, 5), edge=(0, 8), large=(0, 3))) == 0


def test_score_rounds_half_up():
    assert score(_g(large=(1, 8))) == 13  # 12.5 → 13
    assert score(_g(basic=(1, 8))) == 13
    assert score(_g(large=(1, 2))) == 50
    # đúng 57.5; số thực cho 57.49999999999999 → phải tính chính xác để ra 58
    assert score(_g(edge=(7, 10), large=(2, 5))) == 58
    assert score(_g(edge=(1, 2), large=(0, 2))) == 29  # 29.17 → 29


def test_score_ignores_unweighted_groups():
    groups = _g(sample=(0, 2), custom=(0, 3), basic=(5, 5))
    assert score(groups) == 100


def test_group_counts_skips_ran():
    results = [
        {"id": "sample/1", "group": "sample", "status": "ok"},
        {"id": "sample/2", "group": "sample", "status": "wrong"},
        {"id": "basic/001", "group": "basic", "status": "ok"},
        {"id": "basic/002", "group": "basic", "status": "timeout"},
        {"id": "basic/003", "group": "basic", "status": "runtime_error"},
        {"id": "edge/001", "group": "edge", "status": "memory"},
        {"id": "custom/1", "group": "custom", "status": "ran", "got": [0, 1]},
        {"id": "custom/2", "group": "custom", "status": "ran", "got": [1]},
    ]
    assert group_counts(results) == {
        "sample": {"passed": 1, "total": 2},
        "basic": {"passed": 1, "total": 3},
        "edge": {"passed": 0, "total": 1},
    }
    assert "custom" not in group_counts(results)
    assert group_counts([]) == {}
