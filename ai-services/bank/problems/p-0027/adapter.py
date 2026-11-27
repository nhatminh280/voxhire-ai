"""Adapter of p-0027 (CodeContests "1598_D. Training Session").

Original input (multi-case):  t / then t times: n, then n lines "a_i b_i" (topic and difficulty of problem i).
Original output: one integer per case (the number of ways to choose three problems).
Function form: solution(rooms: list[int], slots: list[int]) -> int, one call per case:
  rooms[i] = a_{i+1} (the topic), slots[i] = b_{i+1} (the difficulty), in input order.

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
        if n < 0 or pos + 2 * n > len(tokens):
            raise ValueError("truncated input (missing pairs)")
        pairs = tokens[pos : pos + 2 * n]
        rooms = [int(x) for x in pairs[0::2]]
        slots = [int(x) for x in pairs[1::2]]
        cases.append([rooms, slots])
        pos += 2 * n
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
    rooms, slots = inputs
    parts = [f"1\n{len(rooms)}\n"]
    parts.extend(f"{a} {b}\n" for a, b in zip(rooms, slots))
    return "".join(parts)


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
