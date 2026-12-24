"""W2.1 配对统计：bootstrap 确定性与符号检验正确性。"""
from backend.solver_v2.rsi.stats import bootstrap_ci, paired_deltas, sign_test_p


def test_paired_deltas_and_length_check():
    assert paired_deltas([3.0, 2.5], [1.0, 2.0]) == [2.0, 0.5]
    try:
        paired_deltas([1.0], [1.0, 2.0])
    except ValueError:
        pass
    else:
        raise AssertionError("长度不一致应报错")


def test_bootstrap_is_deterministic_and_zero_safe():
    deltas = [1.0, 0.5, -0.2, 0.8, 0.3] * 10
    a = bootstrap_ci(deltas)
    b = bootstrap_ci(deltas)
    assert a == b
    assert a[1] <= a[0] <= a[2]
    assert bootstrap_ci([0.0] * 40) == (0.0, 0.0, 0.0)
    positive = bootstrap_ci([1.5] * 48)
    assert positive[1] > 0.0


def test_sign_test_matches_manual_binomial():
    # n=5, wins=4 → (C(5,4)+C(5,5))/2^5 = 6/32 = 0.1875
    assert abs(sign_test_p([1, 1, 1, 1, -1]) - 0.1875) < 1e-12
    # 全部平局 → p=1
    assert sign_test_p([0.01, -0.02, 0.0]) == 1.0
