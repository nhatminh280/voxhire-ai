"""Adapter of p-0010 (CodeContests "1598_A. Computer Game").

Original input (multi-case):  t / then t times: n, then two lines of n characters '0'/'1' (row 1, row 2).
Original output: one word per case, YES or NO.
Function form: solution(left: str, right: str) -> bool, one call per case (left = row 1, right = row 2);
YES <-> True, NO <-> False.

Input is read token by token (like `cin >> s`): a row never contains whitespace.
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
        if pos + 3 > len(tokens):
            raise ValueError("truncated input")
        n = int(tokens[pos])
        row1, row2 = tokens[pos + 1], tokens[pos + 2]
        if len(row1) != n or len(row2) != n:
            raise ValueError("row length differs from n")
        cases.append([row1, row2])
        pos += 3
    if pos != len(tokens):
        raise ValueError("trailing tokens")
    return cases


def split_original_output(text: str, cases: list[list]) -> list[str]:
    # one word per case; split on any whitespace (robust to trailing spaces / blank lines)
    parts = text.split()
    if len(parts) != len(cases):
        raise ValueError("number of output words differs from number of cases")
    return parts


def to_stdin(inputs: list) -> str:
    left, right = inputs
    return f"1\n{len(left)}\n{left}\n{right}\n"


def from_stdout(text: str) -> bool:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one word")
    word = tokens[0].upper()
    if word == "YES":
        return True
    if word == "NO":
        return False
    raise ValueError("expected YES or NO")
