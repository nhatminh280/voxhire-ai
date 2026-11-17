"""Adapter of p-0008 (CodeContests "1555_C. Coin Rows").

Original input (multi-case):  t / then t times: m, then the m integers of row 1, then the m integers of row 2.
Original output: one integer per case (the score of the game).
Function form: solution(north: list[int], south: list[int]) -> int, one call per case (north = row 1, south = row 2, in order).

Input is read token by token (like `cin >> x`), so line breaks inside a case do not matter.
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
            raise ValueError("truncated input (missing m)")
        m = int(tokens[pos])
        pos += 1
        if m < 0 or pos + 2 * m > len(tokens):
            raise ValueError("truncated input (missing row values)")
        north = [int(x) for x in tokens[pos : pos + m]]
        south = [int(x) for x in tokens[pos + m : pos + 2 * m]]
        cases.append([north, south])
        pos += 2 * m
    if pos != len(tokens):
        raise ValueError("trailing tokens")
    return cases


def split_original_output(text: str, cases: list[list]) -> list[str]:
    # one integer per case; split on any whitespace (robust to trailing spaces / blank lines)
    parts = text.split()
    if len(parts) != len(cases):
        raise ValueError("number of output values differs from number of cases")
    return parts


def to_stdin(inputs: list) -> str:
    north, south = inputs
    return f"1\n{len(north)}\n{' '.join(map(str, north))}\n{' '.join(map(str, south))}\n"


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
