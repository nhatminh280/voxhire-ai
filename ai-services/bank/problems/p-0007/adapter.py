"""Adapter of p-0007 (CodeContests "1607_A. Linear Keyboard").

Original input (multi-case):  t / then t times: one line with the keyboard (26 letters), one line with the word s.
Original output: one integer per case (the time needed to type s).
Function form: solution(aisle: str, picks: str) -> int, one call per case (aisle = keyboard, picks = s).

Input is read token by token (like `cin >> s`): neither line ever contains whitespace.
"""


def parse_original(text: str) -> list[list]:
    tokens = text.split()
    if not tokens:
        raise ValueError("empty input")
    t = int(tokens[0])
    if t < 1:
        raise ValueError("t must be positive")
    if len(tokens) != 1 + 2 * t:
        raise ValueError("expected exactly 2*t strings after t")
    cases = []
    pos = 1
    for _ in range(t):
        cases.append([tokens[pos], tokens[pos + 1]])
        pos += 2
    return cases


def split_original_output(text: str, cases: list[list]) -> list[str]:
    # one integer per case; split on any whitespace (robust to trailing spaces / blank lines)
    parts = text.split()
    if len(parts) != len(cases):
        raise ValueError("number of output values differs from number of cases")
    return parts


def to_stdin(inputs: list) -> str:
    aisle, picks = inputs
    return f"1\n{aisle}\n{picks}\n"


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
