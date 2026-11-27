# I/O contract — p-0004

Signature: `def solution(flowers: str) -> int`

- `flowers`: the string `s` of ONE test case of the original problem, unchanged; a non-empty Python `str` of
  length at most 50, made only of lowercase Latin letters `a`..`z`. The same letter may occur many times.
- Return value: the single integer the original program prints for that test case, i.e. `k`, the number of
  letters painted red (equivalently green) in a wonderful coloring of `s`. A non-negative Python `int`.

Mapping from the original problem (Codeforces 1551B1 "Wonderful Coloring - 1", CodeContests `1551_B1`):
- Original input: `t` test cases (`1 ≤ t ≤ 1000`); each test case is one line with the string `s`.
  One call = one test case, with `flowers = s`. There is no `t` in the function form.
- Original output: per test case, one line with `k`. The function returns that `k`.
- Story mapping used in the rewritten statement: letter = flower variety, painted red = put in bouquet 1,
  painted green = put in bouquet 2, unpainted = unused; the answer is the size of one bouquet.
- Constraints: `1 ≤ len(flowers) ≤ 50`, only `a`..`z`.
- The function must not read stdin or print; it only returns the integer.
