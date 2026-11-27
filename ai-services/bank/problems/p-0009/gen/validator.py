"""Validator of p-0009: inputs = [camps].

Original constraints: 1 <= t <= 10^4; 1 <= n <= 2*10^5; 0 <= a_i <= n; sum of n over the test cases <= 2*10^5.
One function call is one original test case, so the sum bound becomes n <= 2*10^5.
"""

MIN_N = 1
MAX_N = 200_000


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], list):
        raise ValueError("inputs must be [camps] with camps a list")
    camps = inputs[0]
    n = len(camps)
    if not MIN_N <= n <= MAX_N:
        raise ValueError("1 <= n <= 2*10^5 (n = len(camps), also the sum-of-n bound for one case)")
    for x in camps:
        if type(x) is not int:
            raise ValueError("camps[i] must be an int")
        if not 0 <= x <= n:
            raise ValueError("0 <= camps[i] <= n")
