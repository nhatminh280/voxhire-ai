"""Adapter of p-0022 (CodeContests "1591_B. Array Eversion").

Original input (multi-case):  t / then t times: n, then n integers a_1..a_n.
Original output: one integer per case (the number k of operations after which the array stops changing).
Function form: solution(loads: list[int]) -> int, one call per case (loads = the n integers, in order).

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
    # one integer per case; split on any whitespace (robust to trailing spaces / blank lines)
    parts = text.split()
    if len(parts) != len(cases):
        raise ValueError("number of output values differs from number of cases")
    return parts


def to_stdin(inputs: list) -> str:
    loads = inputs[0]
    return f"1\n{len(loads)}\n{' '.join(map(str, loads))}\n"


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
