# I/O contract — p-0019

Signature: `def solution(clips: list[int], segments: int) -> bool`

- `clips`: the `n` integers `a_1, ..., a_n` of ONE test case of the original problem, in the original order;
  `n = len(clips)`, `1 ≤ n ≤ 10^5`. Every element is a Python `int` with `−10^9 ≤ clips[i] ≤ 10^9`; all elements
  are pairwise distinct.
- `segments`: the original `k`, a Python `int` with `1 ≤ segments ≤ n`.
- Return value: a Python `bool` — `True` exactly when the original program prints "YES" (any letter case) for that
  test case, `False` when it prints "NO".

Mapping from the original problem (Codeforces 1557B "Moamen and k-subarrays", CodeContests `1557_B`):
- Original input: `t` test cases; each gives a line `n k`, then a line with `n` distinct integers. One call = one
  test case, `clips[i] = a_{i+1}`, `segments = k`.
- Original question: split the array into exactly `k` non-empty contiguous subarrays (every element in exactly one),
  reorder the subarrays arbitrarily (elements inside a subarray keep their order), and concatenate them. Answer
  "YES" iff some such choice yields the array sorted in increasing order.
- Constraints: the original "sum of n over all test cases ≤ 3·10^5" is looser than `n ≤ 10^5` for a single call;
  there is no `t` in the function form.
- The function must not read stdin or print; it only returns the boolean. `clips` is not sorted in general.
