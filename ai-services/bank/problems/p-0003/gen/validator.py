"""Validator of p-0003: inputs = [a].

Original constraints: 1 <= t <= 10^5; 1 <= n <= 5*10^5; 0 <= a_i <= n; sum of n over the test cases <= 5*10^5.
One function call is one original test case, so the sum bound becomes n <= 5*10^5.
"""

MIN_N = 1
MAX_N = 500_000


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], list):
        raise ValueError("inputs must be [a] with a a list")
    a = inputs[0]
    n = len(a)
    if not MIN_N <= n <= MAX_N:
        raise ValueError("1 <= n <= 5*10^5 (n = len(a), also the sum-of-n bound for one case)")
    for x in a:
        if type(x) is not int:
            raise ValueError("a[i] must be an int")
        if not 0 <= x <= n:
            raise ValueError("0 <= a[i] <= n")
