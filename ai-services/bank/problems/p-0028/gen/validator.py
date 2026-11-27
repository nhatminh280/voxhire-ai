"""Validator of p-0028: inputs = [crates].

Original constraints: 1 <= t <= 1000 cases; each case 1 <= n <= 40 and s is a string of exactly n lowercase English letters.
One function call is one case, so n = len(crates) (the t bound has no counterpart in the function form).
"""
import re

MIN_N = 1
MAX_N = 40
_LOWER = re.compile(r"[a-z]+")


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1:
        raise ValueError("inputs must be [crates]")
    s = inputs[0]
    if type(s) is not str:
        raise ValueError("crates must be a string")
    if not MIN_N <= len(s) <= MAX_N:
        raise ValueError("1 <= n <= 40 (n = len(crates))")
    if _LOWER.fullmatch(s) is None:
        raise ValueError("crates may only contain lowercase English letters 'a'..'z'")
