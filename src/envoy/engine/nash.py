import numpy as np
from numpy.typing import NDArray


def nash_point(
    own: NDArray[np.float64],
    opp: NDArray[np.float64],
    mask: NDArray[np.bool_],
    d_own: float,
    d_opp: float,
) -> int | None:
    gains = mask & (own > d_own) & (opp > d_opp)
    candidates = np.flatnonzero(gains)
    if candidates.size == 0:
        return None
    left = own.ravel()[candidates] - d_own
    right = opp.ravel()[candidates] - d_opp
    with np.errstate(under="ignore", over="ignore"):
        product = left * right
    best = product.max()
    if best < np.finfo(float).tiny or not np.isfinite(best):
        # Compare normalized products when multiplication loses the exponent.
        a, x = np.frexp(left)
        b, y = np.frexp(right)
        mantissa, shift = np.frexp(a * b)
        exponent = x + y + shift
        product = np.where(exponent == exponent.max(), mantissa, 0.0)
    return int(candidates[int(np.argmax(product))])
