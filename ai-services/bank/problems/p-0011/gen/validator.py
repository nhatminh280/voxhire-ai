"""Validator of p-0011: inputs = [books], books[i] = the armor values of cave i, in order.

Original constraints: 1 <= t <= 10^5; 1 <= n <= 10^5; 1 <= k_i <= 10^5; 1 <= a_{i,j} <= 10^9;
sum of k_i over all test cases <= 10^5. One function call is one original test case, so the sum bound
becomes sum(len(books[i])) <= 10^5 for a single call.
"""

MAX_N = 100_000
MAX_K = 100_000
MAX_TOTAL = 100_000
MAX_V = 10**9


def validate(inputs: list) -> None:
    if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], list):
        raise ValueError("inputs must be [books] with books a list")
    books = inputs[0]
    if not 1 <= len(books) <= MAX_N:
        raise ValueError("1 <= n = len(books) <= 10^5")
    total = 0
    for b in books:
        if not isinstance(b, list):
            raise ValueError("books[i] must be a list")
        if not 1 <= len(b) <= MAX_K:
            raise ValueError("1 <= len(books[i]) <= 10^5")
        total += len(b)
        if total > MAX_TOTAL:
            raise ValueError("sum of len(books[i]) <= 10^5")
        for x in b:
            if type(x) is not int:
                raise ValueError("books[i][j] must be an int")
            if not 1 <= x <= MAX_V:
                raise ValueError("1 <= books[i][j] <= 10^9")
