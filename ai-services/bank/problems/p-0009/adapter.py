"""Adapter of p-0009 (CodeContests "1619_E. MEX and Increments").

Original input (multi-case):  t / then t times: n, then n integers a_1..a_n.
Original output: per case, n + 1 integers (for i = 0..n: the minimum number of +1 operations to make the MEX exactly i, or -1).
Function form: solution(camps: list[int]) -> list[int], one call per case (camps = the n integers, in order; the
returned list holds the n + 1 integers of that case, in order).

Input and output are read token by token (like `cin >> x`), so line breaks and trailing spaces do not matter: the
output of case j is the next n_j + 1 tokens.
"""


def parse_original(text: str) -> list[list]:
    tokens = text.split()
    if not tokens:
        raise ValueError("empty input")
    t = int(tokens[0])
    if t < 1:
        raise ValueError("t must be positive")
    pos = 1
    cases = []
    for _ in range(t):
        if pos >= len(tokens):
            raise ValueError("truncated input (missing n)")
        n = int(tokens[pos])
        pos += 1
        if n < 0 or pos + n > len(tokens):
            raise ValueError("truncated input (missing values)")
        cases.append([[int(x) for x in tokens[pos : pos + n]]])
        pos += n
    if pos != len(tokens):
        raise ValueError("trailing tokens")
    return cases


def split_original_output(text: str, cases: list[list]) -> list[str]:
    tokens = text.split()
    parts = []
    pos = 0
    for case in cases:
        m = len(case[0]) + 1
        if pos + m > len(tokens):
            raise ValueError("output is shorter than n + 1 values per case")
        parts.append(" ".join(tokens[pos : pos + m]))
        pos += m
    if pos != len(tokens):
        raise ValueError("output has more values than n + 1 per case")
    return parts


def to_stdin(inputs: list) -> str:
    camps = inputs[0]
    return f"1\n{len(camps)}\n{' '.join(map(str, camps))}\n"


def from_stdout(text: str) -> list[int]:
    tokens = text.split()
    if not tokens:
        raise ValueError("expected n + 1 integers")
    return [int(x) for x in tokens]
