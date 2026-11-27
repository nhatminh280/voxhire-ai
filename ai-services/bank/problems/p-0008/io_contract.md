# I/O contract — p-0008

Signature: `def solution(north: list[int], south: list[int]) -> int`

- `north`: the `m` integers of row 1 of ONE test case of the original problem, in order (`north[j]` = `a_{1, j+1}`).
- `south`: the `m` integers of row 2 of that test case, in order (`south[j]` = `a_{2, j+1}`).
  `m = len(north) = len(south)`; every element is a Python `int` with `1 ≤ value ≤ 10^4`.
- Return value: the single integer the original program prints for that test case (a Python `int`, `≥ 0`).

Mapping from the original problem (Codeforces 1555C "Coin Rows", CodeContests `1555_C`):
- Original input: `t` test cases; each gives `m`, then a line with row 1 (`m` integers), then a line with row 2.
  One call = one test case. Cell `(i, j)` of the original 2 × m matrix (1-based) is `north[j-1]` for `i = 1` and
  `south[j-1]` for `i = 2`.
- Original output: per test case, the final score of the game: both players go from cell (1, 1) to cell (2, m)
  moving only right or down; the first player collects every cell on their path, then the second player collects the
  cells on their path that the first player did not visit. The score is the second player's total; the first player
  minimises it, the second maximises it, both play optimally.
- Constraints: `1 ≤ m ≤ 10^5`, `1 ≤ a_{i,j} ≤ 10^4` (the original "sum of m over all test cases ≤ 10^5" becomes a bound
  for a single call; there is no `t` in the function form).
- The function must not read stdin or print; it only returns the score.
