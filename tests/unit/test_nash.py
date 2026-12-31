import numpy as np

from envoy.engine.nash import nash_point


def test_nash_point_maximizes_the_product_of_gains() -> None:
    own = np.array([1.0, 0.8, 0.6, 0.4])
    opp = np.array([0.2, 0.7, 0.8, 1.0])
    assert nash_point(own, opp, np.ones(4, dtype=bool), 0.3, 0.3) == 1


def test_nash_point_respects_the_mask() -> None:
    own = np.array([1.0, 0.8, 0.6, 0.4])
    opp = np.array([0.2, 0.7, 0.8, 1.0])
    mask = np.array([True, False, True, True])
    assert nash_point(own, opp, mask, 0.3, 0.3) == 2


def test_nash_point_is_absent_without_mutual_gain() -> None:
    own = np.array([1.0, 0.2])
    opp = np.array([0.1, 0.9])
    assert nash_point(own, opp, np.ones(2, dtype=bool), 0.5, 0.5) is None


def test_nash_preserves_order_when_products_exceed_float_range() -> None:
    for scale in (1e-200, 1e200):
        gains = np.array([scale, 2 * scale, 2 * scale])
        assert nash_point(gains, gains, np.ones(3, dtype=bool), 0.0, 0.0) == 1
