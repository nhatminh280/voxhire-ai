# I/O contract — p-0027

Signature: `def solution(rooms: list[int], slots: list[int]) -> int`

- `rooms`, `slots`: two lists of the same length `n`; item `i` is `(rooms[i], slots[i])` (0-based index `i`).
  Every value is a Python `int` with `1 ≤ value ≤ n`; no two indices have the same pair `(rooms[i], slots[i])`.
- Return value: the number of unordered sets `{i, j, k}` of three different indices such that the three values
  `rooms[i], rooms[j], rooms[k]` are pairwise different, OR the three values `slots[i], slots[j], slots[k]` are
  pairwise different (a set satisfying both is counted once). A non-negative Python `int`, at most `C(n, 3)`.
- The function must not modify its arguments, read stdin or print.

Mapping from the original problem (Codeforces 1598D "Training Session", CodeContests `1598_D`):
- Original input: `t` test cases; each gives `n`, then `n` lines `a_i b_i` (topic and difficulty of problem `i`).
  One call = one test case: `rooms[i] = a_{i+1}` (topic), `slots[i] = b_{i+1}` (difficulty), in input order.
- Original output: per test case, the number of ways to choose three problems whose topics are all different or
  whose difficulties are all different = the return value.
- Constraints: `3 ≤ n ≤ 2·10^5`, `1 ≤ a_i, b_i ≤ n`, all pairs distinct (the original "sum of n over all test cases
  ≤ 2·10^5" becomes a bound for a single call; there is no `t` in the function form). Answers reach ~1.33·10^15.
