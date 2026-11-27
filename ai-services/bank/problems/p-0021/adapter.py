"""Adapter of p-0021 (CodeContests "1619_D. New Year's Problem").

Original input (multi-case):  t / then t times: an empty line, a line "m n", then m lines of n integers
(the number in row i, column j is p_ij: joy of the gift for friend j bought in shop i).
Original output: one integer per case (the maximum possible minimum joy).
Function form: solution(scores: list[list[int]]) -> int, one call per case:
  scores = the m rows of the table, in input order (scores[i][j] = p_{i+1, j+1}); m = len(scores), n = len(scores[0]).

Input is read token by token, so the empty lines between cases do not matter when parsing; `to_stdin` still writes the
empty line before the case because the original format has it (many source solutions consume it with input()).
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
            raise ValueError("truncated input (missing m n)")
        m = int(tokens[pos])
        n = int(tokens[pos + 1])
        pos += 2
        if m < 1 or n < 1:
            raise ValueError("m and n must be positive")
        if pos + m * n > len(tokens):
            raise ValueError("truncated input (missing table values)")
        rows = []
        for _ in range(m):
            rows.append([int(x) for x in tokens[pos : pos + n]])
            pos += n
        cases.append([rows])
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
    scores = inputs[0]
    m, n = len(scores), len(scores[0])
    parts = [f"1\n\n{m} {n}\n"]
    parts.extend(" ".join(str(v) for v in row) + "\n" for row in scores)
    return "".join(parts)


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
