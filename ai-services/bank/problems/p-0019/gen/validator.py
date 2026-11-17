"""Validator of p-0019: inputs = [clips, segments].

Original constraints: 1 <= t <= 10^3; 1 <= k <= n <= 10^5; 0 <= |a_i| <= 10^9 (i.e. -10^9 <= a_i <= 10^9); all a_i
distinct; sum of n over the test cases <= 3*10^5. One function call is one original test case, so the per-case bound
n <= 10^5 is the binding one (it is below the sum bound).
"""

MIN_N = 1
MAX_N = 100_000
MAX_V = 10**9


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError("inputs must be [clips, segments]")
    clips, segments = inputs
    if not isinstance(clips, list):
        raise ValueError("clips must be a list")
    if type(segments) is not int:
        raise ValueError("segments must be an int")
    n = len(clips)
    if not MIN_N <= n <= MAX_N:
        raise ValueError("1 <= n <= 10^5 (n = len(clips))")
    for x in clips:
        if type(x) is not int:
            raise ValueError("clips[i] must be an int")
        if not -MAX_V <= x <= MAX_V:
            raise ValueError("|clips[i]| <= 10^9")
    if len(set(clips)) != n:
        raise ValueError("all clips[i] must be distinct")
    if not 1 <= segments <= n:
        raise ValueError("1 <= segments <= n")
