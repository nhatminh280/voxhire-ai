# converted from solutions/correct/038.py
def solution(left: str, right: str) -> bool:
    n = len(left)
    k = 1
    for i in range(0, n):
        if left[i] == "1" and right[i] == "1":
            k = 0
            break
    return k == 1
