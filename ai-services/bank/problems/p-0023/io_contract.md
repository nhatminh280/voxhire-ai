# I/O contract — p-0023

Signature: `def solution(panel: list[str], min_arm: int) -> bool`

- `panel`: the `n` rows of the field of ONE test case, top row first; `n = len(panel)`, `m = len(panel[0])`, every
  row has exactly `m` characters. Cell `(r, c)` (0-based: row `r` from the top, column `c` from the left) is
  `panel[r][c]`: `'#'` = painted (black), `'.'` = not painted (white).
- `min_arm`: the original `k`, a Python `int` — the minimum size every drawn shape must have.
- Return value: a Python `bool` — `True` exactly when the original program prints "YES" (any letter case) for that
  test case, `False` when it prints "NO".

Mapping from the original problem (Codeforces 1579C "Ticks", CodeContests `1579_C`):
- Original input: `t` test cases; each gives a line `n m k`, then `n` lines of `m` characters, `'*'` (black) or `'.'`
  (white). One call = one test case: `panel[r]` = original row `r + 1` with every `'*'` replaced by `'#'`; `min_arm = k`.
- Original meaning: a "tick" of size `d > 0` with center `(i, j)` paints the cells `(i − h, j − h)` and `(i − h, j + h)`
  for every `h = 0..d` (2d + 1 cells; the center plus two equal diagonal arms going UP). A tick must lie entirely inside
  the field; repainting a black cell keeps it black. The field starts all white. Answer "YES" iff the given field can be
  obtained by drawing some (possibly zero) ticks, each of size `d ≥ k` (sizes may differ), i.e. the black cells are
  exactly the cells painted by those ticks. In the new statement: tick = chevron press, center = tip, size = arm length.
- Constraints: `1 ≤ min_arm ≤ n ≤ 10`, `1 ≤ m ≤ 19`. The original `t ≤ 100` disappears in the function form.
- The function must not read stdin or print; it only returns the boolean.
