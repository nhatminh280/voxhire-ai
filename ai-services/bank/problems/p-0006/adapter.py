"""Adapter of p-0006 (CodeContests "1556_C. Compressed Bracket Sequence").

Original input (ONE case, no t):  n / then n integers c_1..c_n.
Original output: one integer (the number of subsegments that are regular bracket sequences).
Function form: solution(runs: list[int]) -> int, runs = [c_1, ..., c_n] in order (runs[0] is c_1, a run of "(").

Input is read token by token (like `cin >> x`), so line breaks do not matter.
"""


def parse_original(text: str) -> list[list]:
    tokens = text.split()
    if not tokens:
        raise ValueError("empty input")
    n = int(tokens[0])
    if n < 0 or len(tokens) < 1 + n:
        raise ValueError("truncated input (missing values)")
    if len(tokens) != 1 + n:
        raise ValueError("trailing tokens")
    return [[[int(x) for x in tokens[1 : 1 + n]]]]


def split_original_output(text: str, cases: list[list]) -> list[str]:
    # a single integer for the single case; split on any whitespace (robust to trailing spaces / blank lines)
    parts = text.split()
    if len(parts) != len(cases):
        raise ValueError("number of output values differs from number of cases")
    return parts


def to_stdin(inputs: list) -> str:
    runs = inputs[0]
    return f"{len(runs)}\n{' '.join(map(str, runs))}\n"


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
