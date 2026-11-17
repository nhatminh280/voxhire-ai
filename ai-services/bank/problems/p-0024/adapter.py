"""Adapter of p-0024 (CodeContests "1569_D. Inconvenient Pairs").

Original input (several cases):  t / then per case: "n m k", a line of n x-coordinates (vertical streets), a line of
m y-coordinates (horizontal streets), then k lines "x_p y_p" (persons).
Original output: one integer per case (the number of inconvenient pairs).
Function form: solution(v_traces: list[int], h_traces: list[int], probes: list[list[int]]) -> int, one call per case:
  v_traces = the n x-coordinates in input order (strictly increasing, 0 ... 10^6),
  h_traces = the m y-coordinates in input order,
  probes   = the k persons [x_p, y_p] in input order,
  result   = the integer printed for that case.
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
        if pos + 3 > len(tokens):
            raise ValueError("truncated input (missing n, m, k)")
        n, m, k = int(tokens[pos]), int(tokens[pos + 1]), int(tokens[pos + 2])
        pos += 3
        if n < 0 or m < 0 or k < 0:
            raise ValueError("n, m, k must be non-negative")
        if pos + n + m + 2 * k > len(tokens):
            raise ValueError("truncated input (coordinates)")
        xs = [int(v) for v in tokens[pos : pos + n]]
        pos += n
        ys = [int(v) for v in tokens[pos : pos + m]]
        pos += m
        probes = []
        for _ in range(k):
            probes.append([int(tokens[pos]), int(tokens[pos + 1])])
            pos += 2
        cases.append([xs, ys, probes])
    if pos != len(tokens):
        raise ValueError("trailing tokens")
    return cases


def split_original_output(text: str, cases: list[list]) -> list[str]:
    values = text.split()
    if len(values) != len(cases):
        raise ValueError("number of output values differs from number of cases")
    return values


def to_stdin(inputs: list) -> str:
    xs, ys, probes = inputs
    parts = [
        "1\n",
        f"{len(xs)} {len(ys)} {len(probes)}\n",
        " ".join(map(str, xs)) + "\n",
        " ".join(map(str, ys)) + "\n",
    ]
    parts.extend(f"{x} {y}\n" for x, y in probes)
    return "".join(parts)


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
