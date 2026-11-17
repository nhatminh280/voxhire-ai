"""Validator of p-0016: inputs = [lanterns].

Original constraints: 1 <= t <= 100; 1 <= n <= 10^5; s has exactly n lowercase English letters; sum of n over the test
cases <= 2*10^5. One function call is one original test case (n = len(lanterns)), so the bounds become
1 <= len(lanterns) <= 10^5 (the sum bound 2*10^5 is looser than the per-case bound for a single case).
"""
import re

MIN_N = 1
MAX_N = 100_000
_LOWER = re.compile(r"[a-z]+")


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1:
        raise ValueError("inputs must be [lanterns]")
    s = inputs[0]
    if type(s) is not str:
        raise ValueError("lanterns must be a string")
    if not MIN_N <= len(s) <= MAX_N:
        raise ValueError("1 <= n <= 10^5 (n = len(lanterns))")
    if _LOWER.fullmatch(s) is None:
        raise ValueError("lanterns may only contain lowercase English letters 'a'..'z'")
