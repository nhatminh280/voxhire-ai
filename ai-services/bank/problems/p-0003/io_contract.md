# I/O contract — p-0003

Signature: `def solution(a: list[int]) -> int`

- `a`: the `n` integers `a_1, ..., a_n` of ONE test case of the original problem, in the original order;
  `n = len(a)`. Every element is a Python `int` with `0 ≤ a[i] ≤ n`; values may repeat and are not sorted.
- Return value: the single integer the original program prints for that test case, a Python `int` in
  `[0, 998244352]` (already reduced modulo `998244353`, never negative).

Mapping from the original problem (Codeforces 1613D "MEX Sequences", CodeContests `1613_D`):
- Original input: `t` test cases; each gives `n`, then a line with `n` integers. One call = one test case, with
  `a[i]` = the `(i+1)`-th integer of that case (0-based here, 1-based in the original).
- Original output: per test case, the number of non-empty subsequences (chosen by index sets `i_1 < ... < i_m`;
  equal values at different positions count as different subsequences) that are MEX-correct, modulo `998244353`.
  A sequence `x_1..x_k` is MEX-correct if for every `i`, `|x_i − MEX(x_1, ..., x_i)| ≤ 1`, where MEX of a multiset
  is the smallest non-negative integer not in it (e.g. MEX(1, 0, 1, 3) = 2, MEX(2, 1, 5) = 0).
- Constraints: `1 ≤ n ≤ 5·10^5`, `0 ≤ a[i] ≤ n` (the original "sum of n over all test cases ≤ 5·10^5" becomes a
  bound for a single call; there is no `t` in the function form).
- The function must not read stdin or print; it only returns the count.
