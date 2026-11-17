"""Validator of p-0015: inputs = [n, broken_claims, healthy_claims].

Original constraints: 1 <= t <= 10^4; 1 <= n <= 2*10^5; 0 <= m <= 5*10^5; every comment "i j c" has 1 <= i, j <= n and i != j;
the same pair may appear several times; sum of n <= 2*10^5 and sum of m <= 5*10^5 over the test cases.
One function call is one original test case, so the sum bounds become n <= 2*10^5 and m = len(broken_claims) + len(healthy_claims)
<= 5*10^5.
"""

MAX_N = 200_000
MAX_M = 500_000


def _is_int(x: object) -> bool:
    return type(x) is int


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 3:
        raise ValueError("inputs must be [n, broken_claims, healthy_claims]")
    n, broken, healthy = inputs
    if not _is_int(n):
        raise ValueError("n must be an int")
    if not 1 <= n <= MAX_N:
        raise ValueError("1 <= n <= 2*10^5")
    if not isinstance(broken, list) or not isinstance(healthy, list):
        raise ValueError("broken_claims and healthy_claims must be lists")
    if len(broken) + len(healthy) > MAX_M:
        raise ValueError("0 <= m = len(broken_claims) + len(healthy_claims) <= 5*10^5")
    for claims in (broken, healthy):
        for c in claims:
            if not isinstance(c, list) or len(c) != 2:
                raise ValueError("every claim must be a pair [a, b]")
            a, b = c
            if not _is_int(a) or not _is_int(b):
                raise ValueError("claim entries must be ints")
            if not (1 <= a <= n and 1 <= b <= n):
                raise ValueError("1 <= a, b <= n in every claim")
            if a == b:
                raise ValueError("a != b in every claim (a sensor never judges itself)")
