"""Validator of p-0020: inputs = [arrivals, manifest], two strings of lowercase English letters.

Original constraints (one case of Codeforces 1553D): 1 <= |s| <= 10^5, 1 <= |t| <= 10^5, letters 'a'..'z';
the original "total length over all test cases <= 2 * 10^5" is checked per call (|s| + |t| <= 2 * 10^5).
"""
MAX_LEN = 100_000
MAX_TOTAL = 200_000
_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyz")


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError("inputs must be [arrivals, manifest]")
    arrivals, manifest = inputs
    if not isinstance(arrivals, str) or not isinstance(manifest, str):
        raise ValueError("arrivals and manifest must be strings")
    if not 1 <= len(arrivals) <= MAX_LEN:
        raise ValueError("1 <= len(arrivals) <= 10^5")
    if not 1 <= len(manifest) <= MAX_LEN:
        raise ValueError("1 <= len(manifest) <= 10^5")
    if len(arrivals) + len(manifest) > MAX_TOTAL:
        raise ValueError("len(arrivals) + len(manifest) <= 2 * 10^5")
    if not set(arrivals) <= _LETTERS:
        raise ValueError("arrivals must contain only lowercase English letters 'a'..'z'")
    if not set(manifest) <= _LETTERS:
        raise ValueError("manifest must contain only lowercase English letters 'a'..'z'")
