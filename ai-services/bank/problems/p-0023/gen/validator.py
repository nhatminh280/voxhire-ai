"""Validator of p-0023: inputs = [panel, min_arm].

Original constraints (per test case): 1 <= k <= n <= 10, 1 <= m <= 19, n rows of exactly m characters, each '.' or '*'
('*' is '#' in the function form). The original t <= 100 has no counterpart in the function form (one case per call).
"""

MAX_N = 10
MAX_M = 19
CELLS = frozenset(".#")


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError("inputs must be [panel, min_arm]")
    panel, min_arm = inputs
    if not isinstance(panel, list) or not all(isinstance(row, str) for row in panel):
        raise ValueError("panel must be a list of strings")
    n = len(panel)
    if not 1 <= n <= MAX_N:
        raise ValueError("1 <= n = len(panel) <= 10")
    m = len(panel[0])
    if not 1 <= m <= MAX_M:
        raise ValueError("1 <= m = len(panel[0]) <= 19")
    for row in panel:
        if len(row) != m:
            raise ValueError("every row of panel must have the same length m")
        if not set(row) <= CELLS:
            raise ValueError("every cell must be '.' or '#'")
    if type(min_arm) is not int:
        raise ValueError("min_arm must be an int")
    if not 1 <= min_arm <= n:
        raise ValueError("1 <= min_arm <= n")
