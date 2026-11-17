"""Validator of p-0017: inputs = [n, links, events].

Original constraints: 1 <= n <= 2*10^5, 0 <= m <= 2*10^5, 1 <= q <= 2*10^5; every link is "u v" with 1 <= u, v <= n,
u != v, and no friendship is listed twice; queries are "1 u v" (u, v not friends at that moment), "2 u v" (u, v friends at
that moment), each with 1 <= u, v <= n, u != v, or "3"; at least one type-3 query.
A pair is unordered: [u, v] and [v, u] are the same link.
"""

MAX_N = 200_000
MAX_M = 200_000
MAX_Q = 200_000


def _is_int(x: object) -> bool:
    return type(x) is int


def _check_pair(u: object, v: object, n: int, what: str) -> tuple[int, int]:
    if not _is_int(u) or not _is_int(v):
        raise ValueError(f"{what}: endpoints must be ints")
    if not (1 <= u <= n and 1 <= v <= n):
        raise ValueError(f"{what}: 1 <= u, v <= n")
    if u == v:
        raise ValueError(f"{what}: u != v")
    return (u, v) if u < v else (v, u)


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 3:
        raise ValueError("inputs must be [n, links, events]")
    n, links, events = inputs
    if not _is_int(n) or not 1 <= n <= MAX_N:
        raise ValueError("1 <= n <= 2*10^5")
    if not isinstance(links, list) or len(links) > MAX_M:
        raise ValueError("0 <= m = len(links) <= 2*10^5")
    if not isinstance(events, list) or not 1 <= len(events) <= MAX_Q:
        raise ValueError("1 <= q = len(events) <= 2*10^5")
    present: set[tuple[int, int]] = set()
    for link in links:
        if not isinstance(link, list) or len(link) != 2:
            raise ValueError("every link must be [u, v]")
        key = _check_pair(link[0], link[1], n, "link")
        if key in present:
            raise ValueError("no pair is listed twice in links (in either order)")
        present.add(key)
    queries = 0
    for ev in events:
        if not isinstance(ev, list) or not ev or not _is_int(ev[0]):
            raise ValueError("every event must be a non-empty list of ints")
        kind = ev[0]
        if kind == 3:
            if len(ev) != 1:
                raise ValueError("a drill event is exactly [3]")
            queries += 1
        elif kind in (1, 2):
            if len(ev) != 3:
                raise ValueError("an add / remove event is exactly [kind, u, v]")
            key = _check_pair(ev[1], ev[2], n, "event")
            if kind == 1:
                if key in present:
                    raise ValueError("[1, u, v]: u and v must not be linked at that moment")
                present.add(key)
            else:
                if key not in present:
                    raise ValueError("[2, u, v]: u and v must be linked at that moment")
                present.remove(key)
        else:
            raise ValueError("event type must be 1, 2 or 3")
    if queries == 0:
        raise ValueError("at least one [3] event")
