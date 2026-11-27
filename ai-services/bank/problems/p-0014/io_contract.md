# I/O contract — p-0014

Signature: `def solution(days: list[int], kinds: str) -> bool`

- `days`: the `n` integers `a_1, ..., a_n` of ONE test case of the original problem, in the original order;
  `n = len(days)`, `1 ≤ n ≤ 2·10^5`. Every element is a Python `int` with `−10^9 ≤ days[i] ≤ 10^9`; values may repeat.
- `kinds`: a string of length `n`; `kinds[i]` is `'L'` where the original colour of `a_{i+1}` is `'B'` (blue) and
  `'E'` where it is `'R'` (red). No other characters occur.
- Return value: a Python `bool` — `True` exactly when the original program prints "YES" for that test case,
  `False` when it prints "NO".

Mapping from the original problem (Codeforces 1607D "Blue-Red Permutation", CodeContests `1607_D`):
- Original input: `t` test cases; each gives `n`, a line with `n` integers `a_i`, then a line of `n` letters
  `'B'` / `'R'`. One call = one test case, `days[i] = a_{i+1}`, colour letter renamed as above.
- Original question: in one step you may decrease any blue element by 1 or increase any red element by 1. Answer
  "YES" iff after zero or more steps the array can contain every number `1..n` exactly once (in any order).
  Equivalently (as the function's statement puts it): element `i` must end at a distinct value `d` in `1..n` with
  `d ≤ days[i]` for `'L'` and `d ≥ days[i]` for `'E'`.
- Constraints: the original "sum of n over all test cases ≤ 2·10^5" becomes `n ≤ 2·10^5` for a single call; there is
  no `t` in the function form.
- The function must not read stdin or print; it only returns the boolean.
