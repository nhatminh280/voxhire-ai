"""Adapter of p-0015 (CodeContests "1594_D. The Number of Imposters").

Original input (multi-case):  t / then t times: "n m", then m lines "i j c" with c the word `imposter` or `crewmate`.
Original output: one integer per case (the maximum possible number of imposters, or -1).
Function form: solution(n: int, broken_claims: list[list[int]], healthy_claims: list[list[int]]) -> int, one call per case:
  "i j imposter" -> [i, j] in broken_claims,  "i j crewmate" -> [i, j] in healthy_claims
(each list keeps the relative order of the original lines; the answer does not depend on the order of the comments).

Input is read token by token (like `cin >> x`), so line breaks inside a case do not matter. `to_stdin` writes the
`imposter` lines first, then the `crewmate` lines (one comment per line).
"""

_KIND = {"imposter": 1, "crewmate": 0}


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
        if m < 0 or pos + 3 * m > len(tokens):
            raise ValueError("truncated input (missing comments)")
        broken: list[list[int]] = []
        healthy: list[list[int]] = []
        for _ in range(m):
            i, j, word = int(tokens[pos]), int(tokens[pos + 1]), tokens[pos + 2]
            pos += 3
            if word not in _KIND:
                raise ValueError(f"unknown role word {word[:20]!r}")
            (broken if _KIND[word] else healthy).append([i, j])
        cases.append([n, broken, healthy])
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
    n, broken, healthy = inputs
    lines = [f"1\n{n} {len(broken) + len(healthy)}"]
    lines += [f"{a} {b} imposter" for a, b in broken]
    lines += [f"{a} {b} crewmate" for a, b in healthy]
    return "\n".join(lines) + "\n"


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
