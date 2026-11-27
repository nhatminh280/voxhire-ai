"""Adapter of p-0014 (CodeContests "1607_D. Blue-Red Permutation").

Original input (multi-case):  t / then t times: n, then n integers a_1..a_n, then a string of n letters 'B' / 'R'.
Original output: one word per case, "YES" or "NO" in any letter case (the original accepts "Yes", "yes", "nO", ...).
Function form: solution(days: list[int], kinds: str) -> bool, one call per case:
  days = a (same order), kinds[i] = 'L' where the original letter is 'B' (blue: may only go down),
                          kinds[i] = 'E' where the original letter is 'R' (red: may only go up);
  True <=> "YES".

Input is read token by token (like `cin >> x`): the colour string never contains whitespace.
"""

_TO_KIND = {"B": "L", "R": "E"}
_TO_COLOUR = {"L": "B", "E": "R"}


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
        if n < 0 or pos + n + 1 > len(tokens):
            raise ValueError("truncated input (missing values or colours)")
        days = [int(x) for x in tokens[pos : pos + n]]
        pos += n
        colours = tokens[pos]
        pos += 1
        # a letter other than 'B' / 'R' breaks the original constraints: it becomes '?' so that the validator rejects
        # the case (never 'E' / 'L', which would turn an invalid original letter into a valid kind)
        cases.append([days, "".join(_TO_KIND.get(c, "?") for c in colours)])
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
    days, kinds = inputs
    colours = "".join(_TO_COLOUR[k] for k in kinds)
    return f"1\n{len(days)}\n{' '.join(map(str, days))}\n{colours}\n"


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
