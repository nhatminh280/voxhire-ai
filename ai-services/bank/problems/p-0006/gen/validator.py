"""Validator of p-0006: inputs = [runs].

Original constraints (single test case): 1 <= n <= 1000; 1 <= c_i <= 10^9. runs = [c_1, ..., c_n].
"""

MIN_N = 1
MAX_N = 1000
MIN_C = 1
MAX_C = 10**9


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], list):
        raise ValueError("inputs must be [runs] with runs a list")
    runs = inputs[0]
    if not MIN_N <= len(runs) <= MAX_N:
        raise ValueError("1 <= n <= 1000 (n = len(runs))")
    for x in runs:
        if type(x) is not int:
            raise ValueError("runs[i] must be an int")
        if not MIN_C <= x <= MAX_C:
            raise ValueError("1 <= runs[i] <= 10^9")
