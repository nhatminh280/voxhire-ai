"""Adapter của bài đồ chơi "chỉ số của phần tử lớn nhất" (nhiều đáp án).

Định dạng gốc (nhiều ca):  t / rồi t lần: n, rồi n số.  Output gốc: mỗi ca một dòng, chỉ số từ 0.
"""


def parse_original(text: str) -> list[list]:
    tokens = text.split()
    t = int(tokens[0])
    pos = 1
    cases = []
    for _ in range(t):
        n = int(tokens[pos])
        pos += 1
        a = [int(x) for x in tokens[pos : pos + n]]
        if len(a) != n:
            raise ValueError("truncated input")
        cases.append([a])
        pos += n
    if pos != len(tokens):
        raise ValueError("trailing tokens")
    return cases


def split_original_output(text: str, cases: list[list]) -> list[str]:
    lines = [line for line in text.split("\n") if line.strip()]
    if len(lines) != len(cases):
        raise ValueError("number of output lines differs from number of cases")
    return lines


def to_stdin(inputs: list) -> str:
    a = inputs[0]
    return f"1\n{len(a)}\n{' '.join(str(x) for x in a)}\n"


def from_stdout(text: str) -> int:
    tokens = text.split()
    if len(tokens) != 1:
        raise ValueError("expected exactly one integer")
    return int(tokens[0])
