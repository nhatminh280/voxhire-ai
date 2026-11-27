"""Adapter of p-0002 (CodeContests "1551_C. Interesting Story").

Original input (multi-case):  t / then t times: n, then n words (one per line, letters 'a'..'e').
Original output: one integer per case (the maximum number of words).
Function form: solution(bundles: list[str]) -> int, one call per case (bundles = the n words, in order).

Input is read token by token (like `cin >> s`): a word never contains whitespace.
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
        if n < 0 or pos + n > len(tokens):
            raise ValueError("truncated input (missing words)")
        cases.append([list(tokens[pos : pos + n])])
        pos += n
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
    words = inputs[0]
    return "1\n" + str(len(words)) + "\n" + "".join(w + "\n" for w in words)


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
