"""Adapter of p-0001 (CodeContests "1598_C. Delete Two Elements").

Original input (multi-case):  t / then t times: n, then n integers a_1..a_n.
Original output: one integer per case (the number of pairs).
Function form: solution(weights: list[int]) -> int, one call per case (weights = a).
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
            raise ValueError("truncated input (missing array values)")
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
    a = inputs[0]
    return f"1\n{len(a)}\n{' '.join(str(x) for x in a)}\n"


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
