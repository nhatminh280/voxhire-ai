# I/O contract — p-0024
Signature: `def solution(v_traces: list[int], h_traces: list[int], probes: list[list[int]]) -> int`

- `v_traces`: x-coordinates of the vertical lines (each line runs from (x, 0) to (x, 10^6)); strictly increasing,
  `v_traces[0] == 0`, `v_traces[-1] == 10^6`, `2 <= len(v_traces) <= 2*10^5`.
- `h_traces`: y-coordinates of the horizontal lines (each from (0, y) to (10^6, y)); same rules, `2 <= len <= 2*10^5`.
- `probes`: points `[x, y]`, `0 <= x, y <= 10^6`, `2 <= len(probes) <= 3*10^5`; every point lies on at least one line
  (`x in v_traces` or `y in h_traces`, possibly both); no two points are equal; the list is in no particular order.
- Movement is allowed only along the lines (both directions), switching lines at their crossings. For two points,
  "trace length" = length of the shortest such path; "grid gap" = |x1 - x2| + |y1 - y2|.
- Return value: the number of unordered pairs of points whose trace length is STRICTLY greater than their grid gap
  (a Python `int`; it can be as large as about 4.5*10^10).

Mapping from the original problem (Codeforces 1569D "Inconvenient Pairs", CodeContests `1569_D`):
- Original input: `t`, then per test case `n m k`, a line `x_1..x_n` (vertical streets), a line `y_1..y_m`
  (horizontal streets), then `k` lines `x_p y_p` (persons). One call = one test case:
  `v_traces = [x_1..x_n]`, `h_traces = [y_1..y_m]`, `probes[p] = [x_p, y_p]` in input order.
- Original output: one integer per test case (the number of inconvenient pairs) = the return value.
- The sums over test cases (sum n, sum m <= 2*10^5, sum k <= 3*10^5) hold trivially for a single call.
- The function must not read stdin or print; it only returns the integer.
