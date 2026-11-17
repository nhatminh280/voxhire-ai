"""Validator of p-0022: inputs = [loads].

Original constraints: 1 <= t <= 100; 1 <= n <= 2*10^5; 1 <= a_i <= 10^9; sum of n over the test cases <= 2*10^5.
One function call is one original test case, so the sum bound becomes n <= 2*10^5.
"""

MIN_N = 1
MAX_N = 200_000
MIN_V = 1
MAX_V = 10**9


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], list):
        raise ValueError("inputs must be [loads] with loads a list")
    loads = inputs[0]
    n = len(loads)
    if not MIN_N <= n <= MAX_N:
        raise ValueError("1 <= n <= 2*10^5 (n = len(loads), also the sum-of-n bound for one case)")
    for x in loads:
        if type(x) is not int:
            raise ValueError("loads[i] must be an int")
        if not MIN_V <= x <= MAX_V:
            raise ValueError("1 <= loads[i] <= 10^9")
