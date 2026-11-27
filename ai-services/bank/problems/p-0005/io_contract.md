# I/O contract — p-0005

Signature: `def solution(shelves: str, scans: str) -> bool`

- `shelves`: the string `s` of ONE test case of the original problem; `n = len(shelves)`, `1 ≤ n ≤ 500`,
  only lowercase letters `'a'`–`'z'`. `shelves[i]` is the character at (0-based) position `i`.
- `scans`: the string `t` of the same test case; `1 ≤ len(scans) ≤ 2·n − 1`, only lowercase letters `'a'`–`'z'`.
- Return value: a Python `bool` — `True` exactly when the original program prints "YES" for that test case,
  `False` when it prints "NO".

Mapping from the original problem (Codeforces 1553B "Reverse String", CodeContests `1553_B`):
- Original input: `q` test cases; each gives a line with `s`, then a line with `t`. One call = one test case,
  with `shelves = s` and `scans = t`.
- Original question: a chip is placed on any character of `s` (that character is written down), then moved
  right zero or more times, then left zero or more times, never leaving the string; after every move the
  character under the chip is written down. Answer "YES" iff the written string can be exactly `t`.
  (Example from the original statement: s = `abcdef`, place on the 3rd character, 2 moves right, 3 moves left
  → `cdedcb`.)
- Constraints: the original "sum of |s| over all test cases ≤ 500" becomes `len(shelves) ≤ 500` for a single
  call; there is no `q` in the function form.
- The function must not read stdin or print; it only returns the boolean.
