# Brute force straight from the definition: try every non-empty subset of word
# positions, sum letter counts over the chosen words, and call the subset
# interesting if some letter's count exceeds the sum of all other letters
# (2*cnt > total). The answer is the largest such subset size, or 0 if none.
from itertools import combinations


def solution(bundles: list[str]) -> int:
    n = len(bundles)
    for k in range(n, 0, -1):
        for chosen in combinations(range(n), k):
            story = "".join(bundles[i] for i in chosen)
            total = len(story)
            for letter in "abcde":
                if 2 * story.count(letter) > total:
                    return k
    return 0
