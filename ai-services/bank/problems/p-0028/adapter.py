"""Adapter of p-0028 (CodeContests "1552_A. Subsequence Permutation").

Original input (multi-case):  t / then t times: n, then a string s of n lowercase letters.
Original output: one integer per case (the minimum k).
Function form: solution(crates: str) -> int, one call per case (crates = the string s; n = len(crates)).

Input is read token by token (like `cin >> n >> s`), so line breaks and trailing spaces do not matter.
The length n is not a parameter of the function form: parse_original checks it against the string and drops it.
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
            raise ValueError("truncated input (missing n or s)")
        n = int(tokens[pos])
        s = tokens[pos + 1]
        pos += 2
        if len(s) != n:
            raise ValueError("the string length differs from n")
        cases.append([s])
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
    s = inputs[0]
    return f"1\n{len(s)}\n{s}\n"


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
