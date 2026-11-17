"""Adapter of p-0017 (CodeContests "1549_C. Web of Lies").

Original input (single case):  n m / then m lines "u v" / then q / then q lines, each "1 u v", "2 u v" or "3".
Original output: one integer per type-3 query, in order.
Function form: solution(n: int, links: list[list[int]], events: list[list[int]]) -> list[int], one call per input file:
  links  = the m pairs [u, v] in input order (as written, not reordered),
  events = the q queries in order: [1, u, v], [2, u, v] or [3],
  result = the integers printed for the type-3 queries, in order.
"""


def parse_original(text: str) -> list[list]:
    tokens = text.split()
    if len(tokens) < 2:
        raise ValueError("truncated input (missing n, m)")
    n = int(tokens[0])
    m = int(tokens[1])
    if m < 0:
        raise ValueError("m must be non-negative")
    pos = 2
    if pos + 2 * m > len(tokens):
        raise ValueError("truncated input (missing links)")
    links = []
    for _ in range(m):
        links.append([int(tokens[pos]), int(tokens[pos + 1])])
        pos += 2
    if pos >= len(tokens):
        raise ValueError("truncated input (missing q)")
    q = int(tokens[pos])
    pos += 1
    if q < 0:
        raise ValueError("q must be non-negative")
    events = []
    for _ in range(q):
        if pos >= len(tokens):
            raise ValueError("truncated input (missing query)")
        kind = int(tokens[pos])
        pos += 1
        if kind in (1, 2):
            if pos + 2 > len(tokens):
                raise ValueError("truncated input (query operands)")
            events.append([kind, int(tokens[pos]), int(tokens[pos + 1])])
            pos += 2
        elif kind == 3:
            events.append([3])
        else:
            raise ValueError(f"unknown query type {kind}")
    if pos != len(tokens):
        raise ValueError("trailing tokens")
    return [[n, links, events]]


def split_original_output(text: str, cases: list[list]) -> list[str]:
    # a single case; its output is one integer per type-3 query
    if len(cases) != 1:
        raise ValueError("exactly one case per input file")
    queries = sum(1 for ev in cases[0][2] if ev and ev[0] == 3)
    if len(text.split()) != queries:
        raise ValueError("number of output values differs from number of type-3 queries")
    return [text]


def to_stdin(inputs: list) -> str:
    n, links, events = inputs
    parts = [f"{n} {len(links)}\n"]
    parts.extend(f"{a} {b}\n" for a, b in links)
    parts.append(f"{len(events)}\n")
    parts.extend(" ".join(str(x) for x in ev) + "\n" for ev in events)
    return "".join(parts)


def from_stdout(text: str) -> list[int]:
    return [int(tok) for tok in text.split()]
