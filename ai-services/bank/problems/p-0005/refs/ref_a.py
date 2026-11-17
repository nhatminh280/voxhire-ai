# converted from solutions/correct/032.py
def solution(shelves: str, scans: str) -> bool:
    # turning at shelf i: every possible log is a contiguous piece of shelves[0..i] followed by shelves[i-1..0]
    return any(scans in shelves[:i] + shelves[i::-1] for i in range(len(shelves)))
