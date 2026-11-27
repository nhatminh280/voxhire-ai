"""Adapter of p-0011 (CodeContests "1561_C. Deep Down Below").

Original input (multi-case):  t / then t times: n, then n lines "k_i a_{i,1} ... a_{i,k_i}".
Original output: one integer per case (the smallest starting power).
Function form: solution(books: list[list[int]]) -> int, one call per case; books[i] = [a_{i,1}, ..., a_{i,k_i}]
(k_i = len(books[i]) is not passed separately).

Input is read token by token (like `cin >> x`), so line breaks inside a case do not matter.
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
        if pos >= len(tokens):
            raise ValueError("truncated input (missing n)")
        n = int(tokens[pos])
        pos += 1
        if n < 0:
            raise ValueError("n must be non-negative")
        books = []
        for _ in range(n):
            if pos >= len(tokens):
                raise ValueError("truncated input (missing k_i)")
            k = int(tokens[pos])
            pos += 1
            if k < 0 or pos + k > len(tokens):
                raise ValueError("truncated input (missing armor values)")
            books.append([int(x) for x in tokens[pos : pos + k]])
            pos += k
        cases.append([books])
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
    books = inputs[0]
    lines = ["1", str(len(books))]
    lines += [f"{len(b)} {' '.join(map(str, b))}" if b else "0" for b in books]
    return "\n".join(lines) + "\n"


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
