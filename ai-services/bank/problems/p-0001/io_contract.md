# I/O contract — p-0001

Signature: `def solution(weights: list[int]) -> int`

- `weights`: the array `a` of ONE test case of the original problem, in the original order; `n = len(weights)`.
- Return value: the single integer the original program prints for that test case (a non-negative Python `int`).

Mapping from the original problem (Codeforces 1598C "Delete Two Elements", CodeContests `1598_C`):
- Original input: `t` test cases; each gives `n`, then `a_1 … a_n`. One call = one test case, with
  `weights[i] = a_{i+1}` (0-based here, 1-based in the original; the count does not depend on the indexing).
- Original output: per test case, the number of pairs of positions `[i, j]` with `i < j` such that deleting the
  elements at those two positions leaves the remaining `n − 2` elements with a mean exactly equal (as a rational
  number) to the mean of all `n` elements. The mean does not have to be an integer.
- Pairs are pairs of POSITIONS: equal values at different positions are different pairs; a position is never
  paired with itself.
- Constraints: `3 ≤ n ≤ 2·10^5`, `0 ≤ weights[i] ≤ 10^9` (the original "sum of n over all test cases ≤ 2·10^5"
  becomes `n ≤ 2·10^5` for a single call; there is no `t` in the function form).
- The function must not read stdin or print; it only returns the count. `weights` is not guaranteed to be sorted.
