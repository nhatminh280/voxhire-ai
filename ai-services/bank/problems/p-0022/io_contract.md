# I/O contract — p-0022

Signature: `def solution(loads: list[int]) -> int`

- `loads`: the `n` integers `a_1, ..., a_n` of ONE test case of the original problem, in the original order;
  `n = len(loads)`. Every element is a Python `int` with `1 ≤ loads[i] ≤ 10^9`; values may repeat and are not sorted.
- Return value: the single integer the original program prints for that test case, a Python `int` in `[0, n - 1]`.

Mapping from the original problem (Codeforces 1591B "Array Eversion", CodeContests `1591_B`):
- Original input: `t` test cases; each gives `n`, then a line with `n` integers. One call = one test case, with
  `loads[i]` = the `(i+1)`-th integer of that case (0-based here, 1-based in the original).
- Operation ("eversion"): let `x` = the LAST element of the current array. Split the array into the elements `<= x`
  and the elements `> x`, each part keeping its relative order (stable), and replace the array by the first part
  followed by the second part. Example: `[2, 4, 1, 5, 3]` -> `[2, 1, 3] + [4, 5]` -> `[2, 1, 3, 4, 5]`.
- The operation is applied repeatedly to the array. Original output: the minimum `k >= 0` such that the array no
  longer changes after `k` operations (i.e. applying the operation once more to the array obtained after `k`
  operations gives the same sequence of values). `k = 0` when the first operation already changes nothing.
- Constraints: `1 ≤ n ≤ 2·10^5`, `1 ≤ loads[i] ≤ 10^9` (the original "sum of n over all test cases ≤ 2·10^5"
  becomes a bound for a single call; there is no `t` in the function form).
- The function must not read stdin or print; it only returns the integer.
