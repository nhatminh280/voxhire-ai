"""Adapter of p-0018 (CodeContests "1613_E. Crazy Robot").

Original input (multi-case):  t / then t times: "n m", then n rows of m characters over '.', '#', 'L' (exactly one 'L').
Original output: per case, the n rows of the grid with every forceable '.' replaced by '+'.
Function form: solution(layout: list[str]) -> list[str], one call per case. The symbols are renamed:
  original 'L' (lab) <-> 'C' (charging dock), original '+' (forceable) <-> '*'; '.' and '#' are unchanged.

Rows never contain whitespace, so both input and output are read token by token (like `cin >> s`).
"""

_ORIG_IN = frozenset(".#L")
_IN_TO_ORIG = str.maketrans({"C": "L"})
# one pass of str.translate: 'L' -> 'C', '+' -> '*'; a stray 'C' / '*' in an original output is not a valid
# original symbol, so it becomes '?' (never equal to a correct answer) instead of passing as a renamed one
_OUT_FROM_ORIG = str.maketrans({"L": "C", "+": "*", "C": "?", "*": "?"})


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
            raise ValueError("truncated input (missing n m)")
        n, m = int(tokens[pos]), int(tokens[pos + 1])
        pos += 2
        if n < 1 or m < 1 or pos + n > len(tokens):
            raise ValueError("truncated input (missing rows)")
        rows = tokens[pos : pos + n]
        pos += n
        for row in rows:
            if len(row) != m:
                raise ValueError("row length differs from m")
            if not set(row) <= _ORIG_IN:
                raise ValueError("unexpected character in the grid")
        cases.append([[row.replace("L", "C") for row in rows]])
    if pos != len(tokens):
        raise ValueError("trailing tokens")
    return cases


def split_original_output(text: str, cases: list[list]) -> list[str]:
    tokens = text.split()
    need = sum(len(case[0]) for case in cases)
    if len(tokens) != need:
        raise ValueError("number of output rows differs from the total number of grid rows")
    parts = []
    pos = 0
    for case in cases:
        n = len(case[0])
        parts.append("\n".join(tokens[pos : pos + n]) + "\n")
        pos += n
    return parts


def to_stdin(inputs: list) -> str:
    layout = inputs[0]
    return f"1\n{len(layout)} {len(layout[0])}\n" + "".join(row.translate(_IN_TO_ORIG) + "\n" for row in layout)


def from_stdout(text: str) -> list[str]:
    return [row.translate(_OUT_FROM_ORIG) for row in text.split()]
