"""Validator of p-0027: inputs = [rooms, slots], two lists of the same length n.

Original constraints: 1 <= t <= 50000; 3 <= n <= 2*10^5; 1 <= a_i, b_i <= n; no two problems have the same pair (a_i, b_i);
the sum of n over the test cases <= 2*10^5. One function call is one original test case, so the sum bound becomes n <= 2*10^5.
"""
MIN_N = 3
MAX_N = 200_000


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError("inputs must be [rooms, slots]")
    rooms, slots = inputs
    if not isinstance(rooms, list) or not isinstance(slots, list):
        raise ValueError("rooms and slots must be lists")
    n = len(rooms)
    if len(slots) != n:
        raise ValueError("len(rooms) == len(slots) (= n)")
    if not MIN_N <= n <= MAX_N:
        raise ValueError("3 <= n <= 2*10^5 (n = len(rooms), also the sum-of-n bound for one case)")
    for a in rooms:
        if type(a) is not int or not 1 <= a <= n:
            raise ValueError("1 <= rooms[i] <= n (integers)")
    for b in slots:
        if type(b) is not int or not 1 <= b <= n:
            raise ValueError("1 <= slots[i] <= n (integers)")
    if len(set(zip(rooms, slots))) != n:
        raise ValueError("all pairs (rooms[i], slots[i]) must be distinct")
