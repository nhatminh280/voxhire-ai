# I/O contract — p-0016

Signature: `def solution(lanterns: str) -> int`

- `lanterns`: the string `s` of ONE test case of the original problem; `n = len(lanterns)`, `1 ≤ n ≤ 10^5`.
  It is a non-empty Python `str` made only of the lowercase letters `a`..`z`.
- Return value: the single integer the original program prints for that test case: the minimum number of erased
  characters (a Python `int` in `0..n-1`), or `-1` if it is impossible.

Mapping from the original problem (Codeforces 1582C "Grandma Capa Knits a Scarf", CodeContests `1582_C`):
- Original input: `t` test cases; each gives `n`, then the string `s` of length `n`. One call = one test case, with
  `lanterns = s` (the length `n` is not passed separately).
- Original output: per test case, choose exactly one lowercase letter `c` and erase any subset of the positions of `s`
  that hold `c` (possibly none, possibly all); the remaining characters keep their order. Among all choices of `c` and of
  the erased positions that leave a palindrome (reads the same left-to-right and right-to-left), print the smallest
  number of erased characters; print `-1` if no choice leaves a palindrome. Characters other than `c` are never erased.
- An already-palindromic `s` (including `n = 1`) gives `0`.
- Constraints: `1 ≤ n ≤ 10^5` (the original "sum of n ≤ 2·10^5 over all test cases" and `t ≤ 100` do not apply to a
  single call).
- The function must not read stdin or print; it only returns the integer.
