"""Adapter of p-0020 (CodeContests "1553_D. Backspace").

Original input (multi-case):  q / then q times: a line with s, then a line with t (lowercase letters, no spaces).
Original output: one word per case, YES or NO (any letter case is accepted).
Function form: solution(arrivals: str, manifest: str) -> bool, one call per case (arrivals = s, manifest = t);
YES <-> True, NO <-> False.

Input is read token by token (like `cin >> s`): neither string ever contains whitespace.
"""


def parse_original(text: str) -> list[list]:
    tokens = text.split()
    if not tokens:
        raise ValueError("empty input")
    q = int(tokens[0])
    if q < 1:
        raise ValueError("q must be positive")
    pos = 1
    cases = []
    for _ in range(q):
        if pos + 2 > len(tokens):
            raise ValueError("truncated input")
        cases.append([tokens[pos], tokens[pos + 1]])
        pos += 2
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
    arrivals, manifest = inputs
    return f"1\n{arrivals}\n{manifest}\n"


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
