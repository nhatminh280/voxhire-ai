"""Adapter of p-0013 (CodeContests "1613_C. Poisoned Dagger").

Original input (multi-case):  t / then t times: a line "n h", then a line with n integers a_1 < a_2 < ... < a_n.
Original output: one integer per case (the minimum k).
Function form: solution(events: list[int], need: int) -> int, one call per case (events = a_1..a_n in order, need = h).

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
        if pos + 2 > len(tokens):
            raise ValueError("truncated input (missing n / h)")
        n = int(tokens[pos])
        h = int(tokens[pos + 1])
        pos += 2
        if n < 0 or pos + n > len(tokens):
            raise ValueError("truncated input (missing attack times)")
        cases.append([[int(x) for x in tokens[pos : pos + n]], h])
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
    events, need = inputs
    return f"1\n{len(events)} {need}\n{' '.join(map(str, events))}\n"


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
