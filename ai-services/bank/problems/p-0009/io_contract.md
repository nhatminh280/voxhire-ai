# I/O contract — p-0009

Signature: `def solution(camps: list[int]) -> list[int]`

- `camps`: the `n` integers `a_1, ..., a_n` of ONE test case of the original problem, in the original order;
  `n = len(camps)`. Every element is a Python `int` with `0 ≤ camps[i] ≤ n`; values may repeat and are not sorted.
- Return value: a Python `list[int]` of length exactly `n + 1`; element `k` (for `k = 0..n`) is the `k`-th integer the
  original program prints for that test case: the minimum number of operations after which the MEX of the array is
  exactly `k`, or `-1` if no sequence of operations achieves it. Each `k` is answered independently from the original array.
- Operation (original problem): choose any index `j` and increase `camps[j]` by 1 (values can only grow; the same index
  may be chosen any number of times; values may exceed `n`). MEX of an array = the smallest non-negative integer that
  does not occur in it (e.g. MEX(3, 1, 0) = 2, MEX(3, 3, 1, 4) = 0, MEX(2, 0, 1) = 3).
- Answers can exceed 2^31 − 1 (up to about n²/2 ≈ 2·10^10); return exact Python ints.

Mapping from the original problem (Codeforces 1619E "MEX and Increments", CodeContests `1619_E`):
- Original input: `t` test cases; each gives `n`, then a line with `n` integers. One call = one test case, with
  `camps[i]` = the `(i+1)`-th integer of that case (0-based here, 1-based in the original).
- Original output: per test case, `n + 1` integers on one line → the returned list, in the same order.
- Constraints: `1 ≤ n ≤ 2·10^5`, `0 ≤ camps[i] ≤ n` (the original "sum of n over all test cases ≤ 2·10^5" becomes a
  bound for a single call; there is no `t` in the function form).
- The function must not read stdin or print; it only returns the list.
