"""Adapter of p-0025 (CodeContests "1553_C. Penalty").

Original input (multi-case):  t / then t lines, each a string s of exactly 10 characters '1', '0', '?'.
Original output: one integer per case (the minimum possible number of kicks).
Function form: solution(forecasts: list[str]) -> list[int], ONE call for the WHOLE original input:
forecasts = the t strings in order, the returned list = the t integers in order.

Why one call per file (not one call per case like most packages): a case is a fixed-size string of 10 characters, so a
single case can never be "large"; the only size knob of the original is t <= 1000. The batch keeps t as the size of a call.

Input and output are read token by token (like `cin >> s`), so line breaks and trailing spaces do not matter.
"""


def parse_original(text: str) -> list[list]:
    tokens = text.split()
    if not tokens:
        raise ValueError("empty input")
    t = int(tokens[0])
    if t < 1:
        raise ValueError("t must be positive")
    if len(tokens) < 1 + t:
        raise ValueError("truncated input (missing strings)")
    if len(tokens) > 1 + t:
        raise ValueError("trailing tokens")
    return [[list(tokens[1:])]]


def split_original_output(text: str, cases: list[list]) -> list[str]:
    if len(cases) != 1:
        raise ValueError("expected exactly one (batched) case")
    tokens = text.split()
    if len(tokens) != len(cases[0][0]):
        raise ValueError("number of output values differs from the number of strings")
    return [" ".join(tokens)]


def to_stdin(inputs: list) -> str:
    forecasts = inputs[0]
    return f"{len(forecasts)}\n" + "".join(s + "\n" for s in forecasts)


def from_stdout(text: str) -> list[int]:
    tokens = text.split()
    if not tokens:
        raise ValueError("expected one integer per string")
    return [int(x) for x in tokens]
