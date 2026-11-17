"""Validator of p-0014: inputs = [days, kinds].

Original constraints: 1 <= t <= 10^4; 1 <= n <= 2*10^5; -10^9 <= a_i <= 10^9; the colour string has length n and only
'B' / 'R'; sum of n over the test cases <= 2*10^5. One function call is one original test case, so the sum bound becomes
n <= 2*10^5. Colours are renamed: 'B' -> 'L', 'R' -> 'E'.
"""

MIN_N = 1
MAX_N = 200_000
MAX_V = 10**9


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError("inputs must be [days, kinds]")
    days, kinds = inputs
    if not isinstance(days, list):
        raise ValueError("days must be a list")
    if not isinstance(kinds, str):
        raise ValueError("kinds must be a string")
    n = len(days)
    if not MIN_N <= n <= MAX_N:
        raise ValueError("1 <= n <= 2*10^5 (n = len(days), also the sum-of-n bound for one case)")
    for x in days:
        if type(x) is not int:
            raise ValueError("days[i] must be an int")
        if not -MAX_V <= x <= MAX_V:
            raise ValueError("-10^9 <= days[i] <= 10^9")
    if len(kinds) != n:
        raise ValueError("len(kinds) == len(days)")
    if any(c not in "EL" for c in kinds):
        raise ValueError("kinds[i] must be 'E' or 'L'")
