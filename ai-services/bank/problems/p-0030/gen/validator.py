"""Validator of p-0030: inputs = [log].

Original constraints: 1 <= q <= 5*10^5; every query is "1 x" (1 <= x <= 5*10^5) or "2 x y" (1 <= x, y <= 5*10^5);
at least one query of the first type.  Here q = len(log) and every entry is [1, x] or [2, x, y].
"""

MAX_Q = 500_000
MAX_V = 500_000


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1:
        raise ValueError("inputs must be [log]")
    log = inputs[0]
    if not isinstance(log, list) or not 1 <= len(log) <= MAX_Q:
        raise ValueError("1 <= q = len(log) <= 5*10^5")
    adds = 0
    for entry in log:
        if not isinstance(entry, list) or not entry:
            raise ValueError("every entry must be a non-empty list")
        for v in entry:
            if type(v) is not int:
                raise ValueError("every value of an entry must be an int")
        kind = entry[0]
        if kind == 1:
            if len(entry) != 2:
                raise ValueError("a type-1 entry is [1, x]")
            adds += 1
        elif kind == 2:
            if len(entry) != 3:
                raise ValueError("a type-2 entry is [2, x, y]")
        else:
            raise ValueError("the first value of an entry (its type) must be 1 or 2")
        for v in entry[1:]:
            if not 1 <= v <= MAX_V:
                raise ValueError("1 <= x, y <= 5*10^5")
    if adds == 0:
        raise ValueError("at least one entry of type 1")
