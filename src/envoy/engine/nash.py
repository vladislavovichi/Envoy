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
    product = (own.ravel()[candidates] - d_own) * (opp.ravel()[candidates] - d_opp)
    return int(candidates[int(np.argmax(product))])
