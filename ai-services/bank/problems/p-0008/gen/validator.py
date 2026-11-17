"""Validator of p-0008: inputs = [north, south].

Original constraints: 1 <= t <= 10^4; 1 <= m <= 10^5; 1 <= a_{i,j} <= 10^4; sum of m over the test cases <= 10^5.
One function call is one original test case, so the sum bound becomes m <= 10^5. north = row 1, south = row 2, both of length m.
"""

MIN_M = 1
MAX_M = 100_000
MIN_V = 1
MAX_V = 10_000


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError("inputs must be [north, south]")
    north, south = inputs
    if not isinstance(north, list) or not isinstance(south, list):
        raise ValueError("north and south must be lists")
    m = len(north)
    if len(south) != m:
        raise ValueError("len(north) == len(south) == m (two rows of the same length)")
    if not MIN_M <= m <= MAX_M:
        raise ValueError("1 <= m <= 10^5 (m = len(north), also the sum-of-m bound for one case)")
    for row in (north, south):
        for x in row:
            if type(x) is not int:
                raise ValueError("north[j] and south[j] must be ints")
            if not MIN_V <= x <= MAX_V:
                raise ValueError("1 <= north[j], south[j] <= 10^4")
