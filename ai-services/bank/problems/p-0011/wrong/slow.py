# kind: slow
def solution(books: list[list[int]]) -> int:
    # correct but O(n^2): picks the book with the smallest entry requirement by a linear scan each time (no sort)
    n = len(books)
    reqs = []
    for book in books:
        r = 0
        for j, d in enumerate(book):
            r = max(r, d - j + 1)
        reqs.append(r)
    used = [False] * n
    answer = 0
    done = 0
    for _ in range(n):
        best = -1
        for i in range(n):
            if not used[i] and (best < 0 or reqs[i] < reqs[best]):
                best = i
        used[best] = True
        answer = max(answer, reqs[best] - done)
        done += len(books[best])
    return answer
