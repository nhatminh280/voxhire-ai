"""Adapter of p-0026 (CodeContests "1555_D. Say No to Palindromes").

Original input (single case):  "n m" / then the string s (n characters from 'a', 'b', 'c') / then m lines "l r".
Original output: one integer per query, in order (one per line).
Function form: solution(ribbon: str, orders: list[list[int]]) -> list[int], one call per input file:
  ribbon = s (so n = len(ribbon)),
  orders = the m queries [l, r] in input order (1-based, inclusive),
  result = the m printed integers, in order.
"""


def parse_original(text: str) -> list[list]:
    tokens = text.split()
    if len(tokens) < 3:
        raise ValueError("truncated input (missing n, m or the string)")
    n = int(tokens[0])
    m = int(tokens[1])
    s = tokens[2]
    if len(s) != n:
        raise ValueError("the string length differs from n")
    if m < 0:
        raise ValueError("m must be non-negative")
    if len(tokens) != 3 + 2 * m:
        raise ValueError("number of query tokens differs from 2*m")
    orders = [[int(tokens[3 + 2 * i]), int(tokens[4 + 2 * i])] for i in range(m)]
    return [[s, orders]]


def split_original_output(text: str, cases: list[list]) -> list[str]:
    # a single case; its output is one integer per query
    if len(cases) != 1:
        raise ValueError("exactly one case per input file")
    if len(text.split()) != len(cases[0][1]):
        raise ValueError("number of output values differs from the number of queries")
    return [text]


def to_stdin(inputs: list) -> str:
    ribbon, orders = inputs
    parts = [f"{len(ribbon)} {len(orders)}\n", ribbon, "\n"]
    parts.extend(f"{l} {r}\n" for l, r in orders)
    return "".join(parts)


def from_stdout(text: str) -> list[int]:
    return [int(tok) for tok in text.split()]
