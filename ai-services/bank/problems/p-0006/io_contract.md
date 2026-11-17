# I/O contract — p-0006

Signature: `def solution(runs: list[int]) -> int`

- `runs`: the `n` integers `c_1, ..., c_n` of the original input, in the original order; `n = len(runs)`.
  `runs[i]` (0-based) is the original `c_{i+1}`. Each element is a Python `int` with `1 <= runs[i] <= 10^9`.
- Meaning: `runs` is a run-length encoding of a bracket string. `runs[i]` copies of `(` when `i` is even (0-based),
  `runs[i]` copies of `)` when `i` is odd. So `runs[0]` is always a run of `(`. Example: `[3, 2, 1, 3]` encodes
  `((())()))`.
- Return value: the single integer the original program prints: the number of pairs `(l, r)`, `l <= r`, of
  positions in the expanded string such that the substring from `l` to `r` (contiguous, non-empty) is a regular
  (balanced) bracket sequence. Different `(l, r)` pairs count separately even if the substrings are equal.
  It is a non-negative Python `int`; it fits in a signed 64-bit integer (at most about 1.3 * 10^14).

Mapping from the original problem (Codeforces 1556C "Compressed Bracket Sequence", CodeContests `1556_C`):
- Original input: ONE test case (no `t`): a line with `n`, then a line with `c_1 ... c_n`. One call = that case.
- Original output: one integer, the count described above.
- Constraints: `1 <= n <= 1000`, `1 <= c_i <= 10^9` (the expanded string can have up to 10^12 characters).
- In the rewritten statement, `(` is a "push" action, `)` is a "pop" action, and a regular substring is a
  "self-contained window". The function must not read stdin or print; it only returns the count.
