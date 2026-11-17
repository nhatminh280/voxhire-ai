"""Validator of p-0026: inputs = [ribbon, orders].

Original constraints: 1 <= n, m <= 2*10^5; s has n characters, each one of 'a', 'b', 'c'; every query is "l r" with
1 <= l <= r <= n.  Here n = len(ribbon) and m = len(orders).
"""

MAX_N = 200_000
MAX_M = 200_000
_ALPHABET = frozenset("abc")


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError("inputs must be [ribbon, orders]")
    ribbon, orders = inputs
    if not isinstance(ribbon, str):
        raise ValueError("ribbon must be a string")
    n = len(ribbon)
    if not 1 <= n <= MAX_N:
        raise ValueError("1 <= n = len(ribbon) <= 2*10^5")
    if not set(ribbon) <= _ALPHABET:
        raise ValueError("every character of ribbon is 'a', 'b' or 'c'")
    if not isinstance(orders, list) or not 1 <= len(orders) <= MAX_M:
        raise ValueError("1 <= m = len(orders) <= 2*10^5")
    for q in orders:
        if not isinstance(q, list) or len(q) != 2:
            raise ValueError("every order must be [l, r]")
        l, r = q
        if type(l) is not int or type(r) is not int:
            raise ValueError("l and r must be ints")
        if not 1 <= l <= r <= n:
            raise ValueError("1 <= l <= r <= n")
