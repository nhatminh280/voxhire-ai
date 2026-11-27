"""Adapter of p-0029 (CodeContests "1622_C. Set or Decrease").

Original input (multi-case):  t / then t times: a line "n k", then a line with n integers a_1 .. a_n.
Original output: one integer per case (the minimum number of steps).
Function form: solution(setpoints: list[int], cap: int) -> int, one call per case
(setpoints = a_1 .. a_n in order, cap = k).

Input and output are read token by token (like `cin >> x`), so line breaks and extra spaces do not matter.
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
        if pos + 2 > len(tokens):
            raise ValueError("truncated input (missing n or k)")
        n = int(tokens[pos])
        k = int(tokens[pos + 1])
        pos += 2
        if n < 0 or pos + n > len(tokens):
            raise ValueError("truncated input (missing array values)")
        a = [int(x) for x in tokens[pos : pos + n]]
        cases.append([a, k])
        pos += n
    if pos != len(tokens):
        raise ValueError("trailing tokens")
    return cases


def split_original_output(text: str, cases: list[list]) -> list[str]:
    parts = text.split()
    if len(parts) != len(cases):
        raise ValueError("number of output values differs from number of cases")
    return parts


def to_stdin(inputs: list) -> str:
    a, k = inputs
    return f"1\n{len(a)} {k}\n{' '.join(str(x) for x in a)}\n"


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
