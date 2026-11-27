"""Adapter of p-0005 (CodeContests "1553_B. Reverse String").

Original input (multi-case):  q / then q times: a line with the string s, then a line with the string t.
Original output: one word per case, "YES" or "NO" in any letter case (the original accepts "Yes", "yes", "nO", ...).
Function form: solution(shelves: str, scans: str) -> bool, one call per case (shelves = s, scans = t; True <=> "YES").

Input is read token by token (like `cin >> s`): both strings are lowercase letters, never contain whitespace.
"""


def parse_original(text: str) -> list[list]:
    tokens = text.split()
    if not tokens:
        raise ValueError("empty input")
    q = int(tokens[0])
    if q < 1:
        raise ValueError("q must be positive")
    if len(tokens) != 1 + 2 * q:
        raise ValueError("expected exactly 2 strings per test case")
    return [[tokens[1 + 2 * k], tokens[2 + 2 * k]] for k in range(q)]


def split_original_output(text: str, cases: list[list]) -> list[str]:
    # one word per case; split on any whitespace (robust to trailing spaces / blank lines)
    parts = text.split()
    if len(parts) != len(cases):
        raise ValueError("number of output words differs from number of cases")
    return parts


def to_stdin(inputs: list) -> str:
    shelves, scans = inputs
    return f"1\n{shelves}\n{scans}\n"


def from_stdout(text: str) -> bool:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one word")
    word = tokens[0].lower()
    if word == "yes":
        return True
    if word == "no":
        return False
    raise ValueError("expected YES or NO")
