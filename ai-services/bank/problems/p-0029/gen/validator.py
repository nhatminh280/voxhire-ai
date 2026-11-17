"""Validator of p-0029: inputs = [setpoints, cap].

Original constraints (per test case): 1 <= n <= 2*10^5, 1 <= k <= 10^15, 1 <= a_i <= 10^9
(the original "sum of n over all test cases <= 2*10^5" becomes n <= 2*10^5 for one call).
"""

MIN_N = 1
MAX_N = 200_000
MIN_A = 1
MAX_A = 10**9
MIN_K = 1
MAX_K = 10**15


def _is_int(x) -> bool:
    return type(x) is int  # bool is rejected


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError("inputs must be [setpoints, cap]")
    a, k = inputs
    if not isinstance(a, list):
        raise ValueError("setpoints must be a list")
    if not MIN_N <= len(a) <= MAX_N:
        raise ValueError("1 <= n <= 2*10^5 (n = len(setpoints))")
    for x in a:
        if not _is_int(x):
            raise ValueError("setpoints[i] must be an int")
        if not MIN_A <= x <= MAX_A:
            raise ValueError("1 <= setpoints[i] <= 10^9")
    if not _is_int(k):
        raise ValueError("cap must be an int")
    if not MIN_K <= k <= MAX_K:
        raise ValueError("1 <= cap <= 10^15")
