"""Generator of p-0011: inputs = [books], 1 <= n = len(books) <= 10^5, 1 <= len(books[i]), sum(len(books[i])) <= 10^5,
1 <= books[i][j] <= 10^9.

Terms used below: the "entry requirement" of a book is the smallest starting value that clears that book on its own,
max_j(books[i][j] - j) + 1. `_book_with_need` builds a book with a chosen entry requirement (one chosen "binding" chapter
reaches it, every other chapter stays at or below it). `_chain` builds books whose entry requirements form a tight
staircase: in the right reading order every book is entered with exactly the value it needs, so the answer is the chosen
start A and any off-by-one or wrong order changes it. Some chain books get "slack" (a lower requirement) on purpose.

Edge tests add the classic slips: strict ">" (answer = difficulty + 1), forgetting the +1 per chapter inside a book,
ordering by the hardest chapter / by the first chapter / by input order instead of by entry requirement, answers that
are neither the smallest nor the largest requirement, ties and duplicates, and values at 1 and 10^9 (answer 10^9 + 1).
Basic / edge tests keep n <= 1000 books so the O(n^2) wrong/slow.py stays well under the time limit there.
"""
import random

MAX_N = 100_000
MAX_TOTAL = 100_000
MAX_V = 10**9


def _random_books(rng: random.Random, n: int, kmax: int, lo: int, hi: int) -> list[list[int]]:
    return [[rng.randint(lo, hi) for _ in range(rng.randint(1, kmax))] for _ in range(n)]


def _book_with_need(rng: random.Random, k: int, need: int, spread: int = 50) -> list[int]:
    """A book of k chapters whose entry requirement is exactly `need` (2 <= need <= 10^9 + 1)."""
    assert 2 <= need <= MAX_V + 1 and k >= 1
    b_max = min(k - 1, MAX_V + 1 - need)  # binding chapter b holds need - 1 + b <= 10^9
    b = rng.randint(0, b_max)
    book = []
    for j in range(k):
        cap = min(MAX_V, need - 1 + j)  # chapter j may be at most need - 1 + j
        if j == b:
            book.append(need - 1 + j)
        else:
            book.append(rng.randint(max(1, cap - spread), cap))
    return book


def _lengths(rng: random.Random, total: int, kmax: int) -> list[int]:
    """Random book lengths in 1..kmax that add up to exactly `total`."""
    out = []
    left = total
    while left > 0:
        k = min(left, rng.randint(1, kmax))
        out.append(k)
        left -= k
    return out


def _chain(rng: random.Random, lengths: list[int], start: int, slack: float = 0.0, spread: int = 50, shuffle: bool = True) -> list[list[int]]:
    """Books in reading order with entry requirement start + (chapters before); with probability `slack` a book gets a
    lower requirement instead. Order is shuffled unless `shuffle` is False (then it is the increasing-requirement order)."""
    books = []
    done = 0
    for k in lengths:
        need = start + done
        if slack and rng.random() < slack:
            need = max(2, need - rng.randint(1, 3 * k + 5))
        books.append(_book_with_need(rng, k, need, spread))
        done += k
    if shuffle:
        rng.shuffle(books)
    return books


def _basic(rng: random.Random) -> list[dict]:
    tests = []
    for _ in range(4):
        n = rng.randint(1, 6)
        tests.append({"inputs": [_random_books(rng, n, 4, 1, 20)], "covers": "random small: n<=6 books, <=4 chapters, values 1..20"})
    tests.append({"inputs": [_random_books(rng, 20, 5, 1, 50)], "covers": "random n=20, values 1..50"})
    tests.append({"inputs": [_random_books(rng, 100, 10, 1, 1000)], "covers": "random n=100, up to 10 chapters, values 1..1000"})
    tests.append({"inputs": [_chain(rng, [rng.randint(1, 5) for _ in range(50)], rng.randint(100, 1000))], "covers": "tight staircase of 50 books, shuffled (every book entered with exactly its requirement)"})
    tests.append({"inputs": [_random_books(rng, 500, 3, 1, MAX_V)], "covers": "random n=500, values over the full range 1..10^9"})
    tests.append({"inputs": [_chain(rng, [rng.randint(1, 8) for _ in range(1000)], rng.randint(10**6, 10**8), slack=0.3)], "covers": "staircase of 1000 books with 30% slack books, shuffled"})
    return tests


def _edge(rng: random.Random) -> list[dict]:
    staircase = _chain(rng, [rng.randint(1, 4) for _ in range(40)], rng.randint(50, 500), shuffle=False)
    top_lengths = [rng.randint(1, 6) for _ in range(300)]
    return [
        {"inputs": [[[1]]], "covers": "n=1, one chapter, minimum value 1: answer 2 (strict >)"},
        {"inputs": [[[MAX_V]]], "covers": "n=1, one chapter, maximum value 10^9: answer 10^9+1 (binary-search upper bound)"},
        {"inputs": [[[50 + j for j in range(30)]]], "covers": "one book, difficulties rising by exactly 1: every chapter is binding"},
        {"inputs": [[[200 - 3 * j for j in range(40)]]], "covers": "one book sorted descending: the first chapter is binding"},
        {"inputs": [[[1] * 9 + [20]]], "covers": "one book whose last chapter is binding: requirement 12, not max+1 = 21 (growth inside a book)"},
        {"inputs": [[[1, 1, 1, 1, 10], [8]]], "covers": "ordering by hardest chapter is wrong: answer 7 (by hardest chapter gives 9)"},
        {"inputs": [[[2, 30], [10]]], "covers": "ordering by first chapter is wrong: answer 29 (by first chapter gives 30)"},
        {"inputs": [[[3], [3], [3], [20]]], "covers": "answer 18 decided by the last book in reading order, not by the smallest or largest requirement"},
        {"inputs": [[[5, 5, 5] for _ in range(200)]], "covers": "duplicates: 200 identical books (equal requirements)"},
        {"inputs": [[[9], [9, 8, 7, 6, 5], [9, 8, 7], [22, 1]]], "covers": "ties: three books share requirement 10 with different lengths, then one with requirement 23 (answer 14)"},
        {"inputs": [staircase], "covers": "tight staircase given already in increasing-requirement order (sorted)"},
        {"inputs": [staircase[::-1]], "covers": "the same staircase given in decreasing-requirement order (reverse sorted: input order is wrong)"},
        {"inputs": [[[MAX_V] for _ in range(1000)]], "covers": "maximum values: 1000 single-chapter books all 10^9 (answer 10^9+1)"},
        {"inputs": [[[MAX_V] * 1000]], "covers": "maximum values: one book of 1000 chapters all 10^9 (first chapter binding)"},
        {"inputs": [[[1] * rng.randint(1, 50) for _ in range(300)]], "covers": "minimum values: 300 books of 1s (difficulty below index, answer 2)"},
        {"inputs": [_chain(rng, top_lengths, MAX_V + 2 - sum(top_lengths))], "covers": "tight staircase reaching the top of the range (last requirement close to 10^9+1, binding chapters up to 10^9)"},
    ]


def _large(rng: random.Random) -> list[dict]:
    a = MAX_V + 1 - MAX_N
    tight_single = [[a + i - 1] for i in range(1, MAX_N + 1)]
    rng.shuffle(tight_single)
    long_book = [rng.randint(1, MAX_V) for _ in range(MAX_TOTAL)]
    long_book[rng.randint(MAX_TOTAL - 1000, MAX_TOTAL - 1)] = MAX_V  # binding chapter near the end
    side = 316
    return [
        {"inputs": [[[rng.randint(1, MAX_V)] for _ in range(MAX_N)]], "covers": "n=10^5 single-chapter books, random values 1..10^9"},
        {"inputs": [tight_single], "covers": "n=10^5 single-chapter books, tight staircase up to 10^9, shuffled (every book binding)"},
        {"inputs": [[long_book]], "covers": "n=1, one book of 10^5 chapters, random values, binding chapter near the end"},
        {"inputs": [_chain(rng, _lengths(rng, MAX_TOTAL, 5), rng.randint(MAX_V // 2, MAX_V + 1 - MAX_TOTAL), slack=0.2, spread=10**6)], "covers": "about 3.3*10^4 books of 1..5 chapters (total 10^5), staircase with 20% slack, shuffled"},
        {"inputs": [_chain(rng, [side] * side, MAX_V + 1 - side * side, slack=0.5, spread=10**3)], "covers": "316 books x 316 chapters (total 99856), values near 10^9, half of them slack"},
    ]


def generate(group: str, rng: random.Random) -> list[dict]:
    if group == "basic":
        return _basic(rng)
    if group == "edge":
        return _edge(rng)
    if group == "large":
        return _large(rng)
    raise ValueError(f"unknown group {group!r}")


def stress_small(rng: random.Random) -> list:
    # tiny on purpose: n <= 5 books, <= 3 chapters each (<= 15 chapters), values <= 12, so a brute force over all
    # reading orders and starting values finishes instantly
    n = rng.randint(1, 5)
    kind = rng.randrange(3)
    if kind == 0:
        books = _random_books(rng, n, 3, 1, 12)
    elif kind == 1:  # few distinct values: many ties
        books = _random_books(rng, n, 3, 1, 4)
    else:  # small staircase (tight or with slack)
        books = _chain(rng, [rng.randint(1, 3) for _ in range(n)], rng.randint(2, 5), slack=rng.choice((0.0, 0.5)), spread=3)
    return [books]


def stress_large(rng: random.Random) -> list:
    total = rng.randint(80_000, MAX_TOTAL)
    kind = rng.randrange(4)
    if kind == 0:  # many single-chapter books over the full range
        books = [[rng.randint(1, MAX_V)] for _ in range(total)]
    elif kind == 1:  # staircase with random lengths
        kmax = rng.choice((1, 3, 10, 100))
        books = _chain(rng, _lengths(rng, total, kmax), rng.randint(2, MAX_V + 1 - total), slack=rng.choice((0.0, 0.2, 0.6)), spread=rng.choice((5, 10**4, 10**9)))
    elif kind == 2:  # a few long books
        lens = _lengths(rng, total, total // rng.randint(1, 10) + 1)
        books = [[rng.randint(1, MAX_V) for _ in range(k)] for k in lens]
    else:  # values crowded near 10^9
        lens = _lengths(rng, total, rng.choice((1, 2, 7)))
        books = [[MAX_V - rng.randint(0, 1000) for _ in range(k)] for k in lens]
    return [books]
