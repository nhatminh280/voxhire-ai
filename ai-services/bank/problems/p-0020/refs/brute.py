# brute: try every type/Backspace choice for each character of s (all 2^n sequences, deduplicated as the set of reachable texts) and check whether t is reachable
def solution(arrivals: str, manifest: str) -> bool:
    texts = {""}
    for ch in arrivals:
        nxt = set()
        for cur in texts:
            nxt.add(cur + ch)   # type the character
            nxt.add(cur[:-1])   # press Backspace instead (no-op on empty text)
        texts = nxt
    return manifest in texts
