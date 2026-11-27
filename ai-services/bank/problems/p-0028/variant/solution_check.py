def solution(crates):
    s = sorted(crates)
    return sum(1 for a, b in zip(crates, s) if a != b)
