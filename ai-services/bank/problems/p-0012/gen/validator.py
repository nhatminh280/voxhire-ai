"""Validator of p-0012: inputs = [stamps].

Original constraints: 1 <= t <= 1000; 1 <= n <= 2*10^5; -10^9 <= a_i <= 10^9; sum of n over the test cases <= 2*10^5.
One function call is one original test case, so the sum bound becomes n <= 2*10^5.
"""

MIN_N = 1
MAX_N = 200_000
MAX_ABS = 10**9


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], list):
        raise ValueError("inputs must be [stamps] with stamps a list")
    stamps = inputs[0]
    n = len(stamps)
    if not MIN_N <= n <= MAX_N:
        raise ValueError("1 <= n <= 2*10^5 (n = len(stamps), also the sum-of-n bound for one case)")
    for x in stamps:
        if type(x) is not int:
            raise ValueError("stamps[i] must be an int")
        if not -MAX_ABS <= x <= MAX_ABS:
            raise ValueError("-10^9 <= stamps[i] <= 10^9")
