# I/O contract — p-0030
Signature: `def solution(log: list[list[int]]) -> list[int]`

- `log`: a list of `q` entries (`1 <= q <= 5*10^5`), processed in order, starting from an EMPTY sequence `a`.
  Each entry is one of:
  - `[1, x]` (`1 <= x <= 5*10^5`): append `x` to the end of `a`;
  - `[2, x, y]` (`1 <= x, y <= 5*10^5`): replace every element of `a` that currently equals `x` by `y`
    (only elements already in `a` at that moment; elements appended later are not affected; `x == y` is allowed and
    changes nothing; `x` may be absent from `a`).
  At least one entry has type 1.
- Return value: the final sequence `a` as a list of Python `int`s, in append order. Its length equals the number of
  type-1 entries.

Mapping from the original problem (Codeforces 1620E "Replace the Numbers", CodeContests `1620_E`):
- Original input: `q`, then `q` lines, each `1 x` or `2 x y`. One call = one input file: `log[i]` is the `(i+1)`-th
  query line as a list of ints (`[1, x]` or `[2, x, y]`, the leading query type kept).
- Original output: one line with the final array (`k` numbers, `k` = number of type-1 queries); the return value lists
  them in order.
- The function must not read stdin or print; it only returns the list.
