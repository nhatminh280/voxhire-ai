"""Validator of p-0005: inputs = [shelves, scans].

Original constraints: 1 <= q <= 500; 1 <= |s| <= 500; 1 <= |t| <= 2*|s| - 1; s and t are lowercase English letters;
sum of |s| over the test cases <= 500. One function call is one original test case, so the sum bound becomes |s| <= 500.
"""

MAX_N = 500


def _lowercase(x: str) -> bool:
    return all("a" <= c <= "z" for c in x)


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError("inputs must be [shelves, scans]")
    shelves, scans = inputs
    if type(shelves) is not str or type(scans) is not str:
        raise ValueError("shelves and scans must be strings")
    n = len(shelves)
    if not 1 <= n <= MAX_N:
        raise ValueError("1 <= len(shelves) <= 500 (also the sum-of-|s| bound for one case)")
    if not 1 <= len(scans) <= 2 * n - 1:
        raise ValueError("1 <= len(scans) <= 2*len(shelves) - 1")
    if not _lowercase(shelves):
        raise ValueError("shelves must consist of lowercase English letters a-z")
    if not _lowercase(scans):
        raise ValueError("scans must consist of lowercase English letters a-z")
