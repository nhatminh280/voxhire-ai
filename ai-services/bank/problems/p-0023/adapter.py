"""Adapter of p-0023 (CodeContests "1579_C. Ticks").

Original input (multi-case):  t / then t times: a line "n m k", then n lines of m characters each ('.' or '*').
Original output: one word per case, "YES" or "NO" in any letter case.
Function form: solution(panel: list[str], min_arm: int) -> bool, one call per case
(panel = the n rows with '*' renamed to '#', min_arm = k; True <=> "YES").

The renaming is the swap '*' <-> '#' (every other character is kept as is), so it is a bijection: a stray '#' in an original
input becomes '*' in the function form and is rejected by the validator, exactly like any other foreign character.
Rows are read token by token (like `cin >> row`): a valid row never contains whitespace.
"""

_TO_FN = str.maketrans({"*": "#", "#": "*"})
_TO_ORIG = _TO_FN  # the swap is its own inverse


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
            raise ValueError("truncated input (n m k)")
        n, m, k = int(tokens[pos]), int(tokens[pos + 1]), int(tokens[pos + 2])
        pos += 3
        if n < 1 or m < 1:
            raise ValueError("n and m must be positive")
        rows = tokens[pos : pos + n]
        if len(rows) != n:
            raise ValueError("truncated input (rows)")
        for row in rows:
            if len(row) != m:
                raise ValueError("row length differs from m")
        pos += n
        cases.append([[row.translate(_TO_FN) for row in rows], k])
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
    panel, min_arm = inputs
    rows = "\n".join(row.translate(_TO_ORIG) for row in panel)
    return f"1\n{len(panel)} {len(panel[0])} {min_arm}\n{rows}\n"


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
