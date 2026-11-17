"""Validator of p-0013: inputs = [events, need].

Original constraints: 1 <= t <= 1000; 1 <= n <= 100; 1 <= h <= 10^18; 1 <= a_i <= 10^9; a_i < a_{i+1}.
One function call is one original test case: events = a_1..a_n (n = len(events)), need = h. There is no bound on the sum of n.
"""

MIN_N, MAX_N = 1, 100
MIN_T, MAX_T = 1, 10**9
MIN_NEED, MAX_NEED = 1, 10**18


def _is_int(x: object) -> bool:
    return type(x) is int  # bool is not an int here


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError("inputs must be [events, need]")
    events, need = inputs
    if not isinstance(events, list):
        raise ValueError("events must be a list")
    n = len(events)
    if not MIN_N <= n <= MAX_N:
        raise ValueError("1 <= n <= 100 (n = len(events))")
    for x in events:
        if not _is_int(x):
            raise ValueError("events[i] must be an int")
        if not MIN_T <= x <= MAX_T:
            raise ValueError("1 <= events[i] <= 10^9")
    for i in range(n - 1):
        if not events[i] < events[i + 1]:
            raise ValueError("events must be strictly increasing (a_i < a_{i+1})")
    if not _is_int(need):
        raise ValueError("need must be an int")
    if not MIN_NEED <= need <= MAX_NEED:
        raise ValueError("1 <= need <= 10^18")
