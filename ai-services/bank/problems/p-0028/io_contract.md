# I/O contract — p-0028

Signature: `def solution(crates: str) -> int`

- `crates`: the string `s` of ONE test case of the original problem; `n = len(crates)`, `1 ≤ n ≤ 40`.
  Every character is a lowercase English letter `'a'..'z'`; letters may repeat and are in no particular order.
- Return value: the single integer the original program prints for that test case, a Python `int` in `[0, n]`.

Mapping from the original problem (Codeforces 1552A "Subsequence Permutation", CodeContests `1552_A`):
- Original input: `t` test cases (`1 ≤ t ≤ 1000`); each gives `n`, then the string `s` of length `n`.
  One call = one test case: `crates = s` (the length `n` is not passed, it is `len(crates)`).
- Original output: per test case, the minimum `k` (`0 ≤ k ≤ n`) such that choosing exactly `k` positions of `s`,
  and rearranging the characters at those positions among those same positions in any order (all other
  positions keep their characters), can make the whole string sorted in non-decreasing alphabetical order.
  The operation is done exactly once; `k = 0` (change nothing) is allowed.
- In the rewritten story: slot `i` = position `i` (0-based), a crate's zone code = the character, "tidy row" =
  non-decreasing alphabetical order, picked crates = the `k` chosen positions.
- The function must not read stdin or print; it only returns the integer.
