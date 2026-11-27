"""Adapter of p-0030 (CodeContests "1620_E. Replace the Numbers").

Original input (single case):  q / then q lines, each "1 x" or "2 x y".
Original output: one line with the k numbers of the final array (k = number of "1 x" lines).
Function form: solution(log: list[list[int]]) -> list[int], one call per input file:
  log[i] = the (i+1)-th query line as a list of ints: [1, x] or [2, x, y],
  result = the final array, in order (k numbers).
"""


def parse_original(text: str) -> list[list]:
    tokens = text.split()
    if not tokens:
        raise ValueError("empty input")
    q = int(tokens[0])
    if q < 0:
        raise ValueError("q must be non-negative")
    pos = 1
    log = []
    for _ in range(q):
        if pos >= len(tokens):
            raise ValueError("truncated input (missing a query)")
        kind = int(tokens[pos])
        if kind == 1:
            width = 2
        elif kind == 2:
            width = 3
        else:
            raise ValueError("query type must be 1 or 2")
        if pos + width > len(tokens):
            raise ValueError("truncated input (incomplete query)")
        log.append([int(tok) for tok in tokens[pos : pos + width]])
        pos += width
    if pos != len(tokens):
        raise ValueError("trailing tokens")
    return [[log]]


def split_original_output(text: str, cases: list[list]) -> list[str]:
    # a single case; its output is the final array (one number per "1 x" query)
    if len(cases) != 1:
        raise ValueError("exactly one case per input file")
    k = sum(1 for entry in cases[0][0] if entry[0] == 1)
    if len(text.split()) != k:
        raise ValueError("number of output values differs from the number of type-1 queries")
    return [text]


def to_stdin(inputs: list) -> str:
    log = inputs[0]
    parts = [f"{len(log)}\n"]
    parts.extend(" ".join(str(v) for v in entry) + "\n" for entry in log)
    return "".join(parts)


def from_stdout(text: str) -> list[int]:
    return [int(tok) for tok in text.split()]
