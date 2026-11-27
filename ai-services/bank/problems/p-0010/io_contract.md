# I/O contract — p-0010

Signature: `def solution(left: str, right: str) -> bool`

- `left`: row 1 of the level of ONE test case of the original problem; `right`: row 2. Both are Python `str` of the
  same length `n`, made only of `'0'` (safe cell) and `'1'` (trap cell). `left[i]` / `right[i]` is column `i + 1`.
- Return value: `True` if the original program prints `YES` for that test case, `False` if it prints `NO`.

Mapping from the original problem (Codeforces 1598A "Computer Game", CodeContests `1598_A`):
- Original input: `t` test cases; each gives `n`, then two lines of `n` characters (row 1, then row 2). One call =
  one test case, with `left` = the row-1 line and `right` = the row-2 line, unchanged.
- Original output: per test case, `YES` if a character starting in cell (row 1, column 1) can reach cell
  (row 2, column n), else `NO`. One move goes from cell (x1, y1) to any other cell (x2, y2) of the 2 x n grid with
  `|x1 - x2| <= 1` and `|y1 - y2| <= 1` (side or corner neighbours); the character may never stand on a trap cell
  and never leaves the grid. Any number of moves is allowed, in any direction.
- Constraints: `3 <= n <= 100`; `left[0] == '0'` and `right[n - 1] == '0'` (start and goal are safe). The original
  `t <= 100` disappears in the function form (no `t`).
- The function must not read stdin or print; it only returns the boolean.
