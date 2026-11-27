"""Adapter of p-0004 (CodeContests "1551_B1. Wonderful Coloring - 1").

Original input (multi-case):  t / then t lines, each one non-empty word of lowercase Latin letters (length <= 50).
Original output: one integer per case (the number of letters painted red in a wonderful coloring).
Function form: solution(flowers: str) -> int, one call per case (flowers = the word of that case).

Input is read token by token (like `cin >> s`): a word never contains whitespace.
"""


def parse_original(text: str) -> list[list]:
    tokens = text.split()
    if not tokens:
        raise ValueError("empty input")
    t = int(tokens[0])
    if t < 1:
        raise ValueError("t must be positive")
    if len(tokens) != 1 + t:
        raise ValueError("expected exactly t words after t")
    return [[w] for w in tokens[1:]]


def split_original_output(text: str, cases: list[list]) -> list[str]:
    # one integer per case; split on any whitespace (robust to trailing spaces / blank lines)
    parts = text.split()
    if len(parts) != len(cases):
        raise ValueError("number of output values differs from number of cases")
    return parts


def to_stdin(inputs: list) -> str:
    return "1\n" + inputs[0] + "\n"


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
