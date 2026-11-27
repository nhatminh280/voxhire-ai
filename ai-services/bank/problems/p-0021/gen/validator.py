"""Validator of p-0021: inputs = [scores] with m = len(scores) rows of n = len(scores[0]) integers.

Original constraints (one case): 2 <= n, 2 <= n*m <= 10^5 (so m >= 1), 1 <= p_ij <= 10^9; every row has n values.
The original sum of n*m over all cases <= 10^5 is implied for a single call.
"""
MAX_CELLS = 100_000
MAX_V = 10**9


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1:
        raise ValueError("inputs must be [scores]")
    scores = inputs[0]
    if not isinstance(scores, list) or not scores:
        raise ValueError("scores must be a non-empty list of rows (m >= 1)")
    if not all(isinstance(row, list) for row in scores):
        raise ValueError("every row of scores must be a list")
    m = len(scores)
    n = len(scores[0])
    if n < 2:
        raise ValueError("2 <= n (number of columns)")
    if any(len(row) != n for row in scores):
        raise ValueError("every row must have exactly n values (rectangular table)")
    if not 2 <= m * n <= MAX_CELLS:
        raise ValueError("2 <= n*m <= 10^5")
    for row in scores:
        for v in row:
            if type(v) is not int or not 1 <= v <= MAX_V:
                raise ValueError("1 <= scores[i][j] <= 10^9 (integers)")
