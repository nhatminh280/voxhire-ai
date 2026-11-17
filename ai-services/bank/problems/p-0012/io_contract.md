# I/O contract — p-0012

Signature: `def solution(stamps: list[int]) -> int`

- `stamps`: the `n` integers `a_1, ..., a_n` of ONE test case of the original problem, in the original order;
  `n = len(stamps)`. Every element is a Python `int` with `-10^9 ≤ stamps[i] ≤ 10^9`; values may repeat and are not sorted.
- Return value: the single integer the original program prints for that test case, a non-negative Python `int`
  (it can exceed `2^31 − 1`; it is at most `n·(n−1)/2`).

Mapping from the original problem (Codeforces 1579E2 "Array Optimization by Deque", CodeContests `1579_E2`):
- Original input: `t` test cases; each gives `n`, then a line with `n` integers. One call = one test case, with
  `stamps[i]` = the `(i+1)`-th integer of that case (0-based here, 1-based in the original).
- Original output: per test case, the minimum number of inversions of the final deque. The elements are pushed into an
  initially empty deque in the order `stamps[0], stamps[1], ..., stamps[n-1]`; each element is pushed either to the
  front or to the back (chosen independently per element). An inversion of the final sequence `d` is a pair of indices
  `i < j` with `d[i] > d[j]` (strictly greater; equal values never form an inversion).
- In the story, "clip" = element, "spliced onto the front / back of the reel" = pushed to the front / back of the deque,
  "time slip" = inversion of the final sequence read from front to back.
- Constraints: `1 ≤ n ≤ 2·10^5`, `-10^9 ≤ stamps[i] ≤ 10^9` (the original "sum of n over all test cases ≤ 2·10^5"
  becomes a bound for a single call; there is no `t` in the function form).
- The function must not read stdin or print; it only returns the count.
