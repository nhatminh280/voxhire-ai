"""Validator of p-0002: inputs = [bundles].

Original constraints: 1 <= t <= 5000; 1 <= n <= 2*10^5; every word is a non-empty string over 'a'..'e';
sum of n over the test cases <= 2*10^5; sum of the word lengths over the test cases <= 4*10^5.
One function call is one original test case, so the sum bounds become n <= 2*10^5 and total length <= 4*10^5.
"""
import re

MIN_N = 1
MAX_N = 200_000
MAX_TOTAL = 400_000
_WORD = re.compile(r"[a-e]+")


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], list):
        raise ValueError("inputs must be [bundles] with bundles a list")
    words = inputs[0]
    if not MIN_N <= len(words) <= MAX_N:
        raise ValueError("1 <= n <= 2*10^5 (n = len(bundles), also the sum-of-n bound for one case)")
    total = 0
    for w in words:
        if type(w) is not str:
            raise ValueError("bundles[i] must be a string")
        if not w:
            raise ValueError("bundles[i] must be non-empty")
        if _WORD.fullmatch(w) is None:
            raise ValueError("bundles[i] may only contain the letters 'a', 'b', 'c', 'd', 'e'")
        total += len(w)
    if total > MAX_TOTAL:
        raise ValueError("total length of all bundles <= 4*10^5 (the sum-of-lengths bound for one case)")
