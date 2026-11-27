# converted from solutions/correct/005.py
def solution(crates: str) -> int:
    ordered = sorted(crates)
    picked = 0
    for i in range(len(crates)):
        if crates[i] != ordered[i]:
            picked += 1
    return picked
