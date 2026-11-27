# converted from solutions/correct/018.py
def solution(books: list[list[int]]) -> int:
    # entry requirement of each book: max over chapters of (difficulty - index + 1), paired with its length
    L = []
    for book in books:
        my_max = 0
        for j in range(len(book)):
            my_max = max(my_max, book[j] - j + 1)
        L.append([my_max, len(book)])
    L = sorted(L)
    answer = L[0][0]
    curr = 0
    for i in range(len(L)):
        answer = max(answer, L[i][0] - curr)
        curr += L[i][1]
    return answer
