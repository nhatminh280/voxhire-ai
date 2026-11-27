"""Adapter of p-0019 (CodeContests "1557_B. Moamen and k-subarrays").

Original input (multi-case):  t / then t times: a line "n k", then a line with n integers a_1..a_n.
Original output: one word per case, "YES" or "NO" in any letter case (the original accepts "Yes", "yes", "nO", ...).
Function form: solution(clips: list[int], segments: int) -> bool, one call per case:
  clips = a (same order), segments = k; True <=> "YES".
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
            raise ValueError("truncated input (missing n or k)")
        n = int(tokens[pos])
        k = int(tokens[pos + 1])
        pos += 2
        if n < 0 or pos + n > len(tokens):
            raise ValueError("truncated input (missing values)")
        cases.append([[int(x) for x in tokens[pos : pos + n]], k])
        pos += n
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
    clips, segments = inputs
    return f"1\n{len(clips)} {segments}\n{' '.join(map(str, clips))}\n"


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
