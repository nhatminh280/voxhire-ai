# I/O contract — p-0029

Signature: `def solution(setpoints: list[int], cap: int) -> int`

- `setpoints`: the array `a_1 .. a_n` of ONE test case of the original problem, in the original order; `n = len(setpoints)`,
  `1 ≤ n ≤ 2·10^5`, every element a Python `int` with `1 ≤ setpoints[i] ≤ 10^9` (values may repeat, the list is not sorted).
- `cap`: the integer `k` of that test case, a Python `int` with `1 ≤ cap ≤ 10^15` (does not fit in 32 bits).
- Return value: the single integer the original program prints for that test case (a non-negative Python `int`).

Mapping from the original problem (Codeforces 1622C "Set or Decrease", CodeContests `1622_C`):
- Original input: `t` test cases; each gives a line `n k`, then a line with `n` integers. One call = one test case,
  with `setpoints[i] = a_(i+1)` (0-based here, 1-based in the original) and `cap = k`. There is no `t` in the function form;
  the original "sum of n over all test cases ≤ 2·10^5" becomes `n ≤ 2·10^5` for a single call.
- Original output: per test case, the minimum number of steps to make the array sum `≤ k`, where one step is either
  (a) pick an index `i` and decrease `a_i` by 1, or (b) pick indices `i`, `j` and set `a_i = a_j` (the current value of `a_j`).
  Values may become zero or negative. If the sum is already `≤ k`, the answer is `0`.
- The function must not read stdin or print, and should not rely on mutating `setpoints`; it only returns the count.
