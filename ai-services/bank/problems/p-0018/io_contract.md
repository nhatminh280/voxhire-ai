# I/O contract — p-0018

Signature: `def solution(layout: list[str]) -> list[str]`

- `layout`: the grid of ONE test case of the original problem, row by row, top to bottom; `n = len(layout)` rows,
  each a Python `str` of exactly `m` characters. Cell `(i, j)` is `layout[i][j]`: `'.'` free, `'#'` blocked,
  `'C'` the single special cell (the original lab). Everything outside the grid is blocked.
- Return value: a new list of `n` strings of length `m` — the same grid where every `'.'` from which the original
  answer is "yes" is replaced by `'*'`; `'#'`, `'C'` and the remaining `'.'` cells are copied unchanged.

Mapping from the original problem (Codeforces 1613E "Crazy Robot", CodeContests `1613_E`):
- Original input: `t` test cases; each gives `n m`, then `n` lines of `m` characters over `.`, `#`, `L`.
  One call = one test case; the symbol `L` (lab) is renamed `'C'`, `.` and `#` are unchanged.
- Original output: per test case, the grid with each free cell from which the robot can be forced to reach the lab
  replaced by `+`. Here `+` is renamed `'*'` and the lab is printed as `'C'`.
- Rules of the original (unchanged): each step one direction is commanded; the robot moves to a neighbouring
  non-blocked cell in any direction DIFFERENT from the commanded one (its choice, assume the worst); if no such
  direction exists it stays. A free cell qualifies if commands can be chosen (seeing the robot each step) so that
  the robot reaches the lab after finitely many steps no matter what it chooses.
- Constraints: `1 ≤ n, m ≤ 10^6`, `n·m ≤ 10^6`, exactly one `'C'` (the original "sum of n·m over all test cases"
  becomes a bound for a single call; there is no `t` in the function form).
- The function must not read stdin or print; it only returns the list.
