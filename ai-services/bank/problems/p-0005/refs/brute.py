# brute: enumerate every start position, every number of right moves and every number of left moves; simulate and compare the written string to scans
def solution(shelves: str, scans: str) -> bool:
    n = len(shelves)
    for start in range(n):
        for rights in range(n - start):
            for lefts in range(start + rights + 1):
                pos = start
                written = [shelves[pos]]
                for _ in range(rights):
                    pos += 1
                    written.append(shelves[pos])
                for _ in range(lefts):
                    pos -= 1
                    written.append(shelves[pos])
                if "".join(written) == scans:
                    return True
    return False
