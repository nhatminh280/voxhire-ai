"""Validator of p-0001: inputs = [weights].

Original constraints: 3 <= n <= 2*10^5, 0 <= a_i <= 10^9, sum of n over the test cases <= 2*10^5.
One function call is one original test case, so the sum-of-n bound becomes n <= 2*10^5 for the call.
"""

MIN_N = 3
MAX_N = 200_000
MAX_V = 10**9


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], list):
        raise ValueError("inputs must be [weights] with weights a list")
    a = inputs[0]
    if not MIN_N <= len(a) <= MAX_N:
        raise ValueError("3 <= n <= 2*10^5 (n = len(weights), also the sum-of-n bound for one case)")
    for x in a:
        if type(x) is not int:
            raise ValueError("weights[i] must be an int")
        if not 0 <= x <= MAX_V:
            raise ValueError("0 <= weights[i] <= 10^9")
