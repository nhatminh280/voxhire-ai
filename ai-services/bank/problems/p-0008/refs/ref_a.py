# converted from solutions/correct/020.py
def solution(north: list[int], south: list[int]) -> int:
    m = len(north)
    # harvester crosses at planter 0: the gleaner can take north[1..m-1] (south[0..-1] is empty)
    top = sum(north) - north[0]  # north planters east of the crossing
    bottom = 0  # south planters west of the crossing
    answer = top
    for i in range(m - 1):  # crossing moves from planter i to planter i + 1
        top -= north[i + 1]
        bottom += south[i]
        answer = min(answer, max(top, bottom))
    return answer
