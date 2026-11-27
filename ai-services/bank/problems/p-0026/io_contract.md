# I/O contract — p-0026
Signature: `def solution(ribbon: str, orders: list[list[int]]) -> list[int]`

- `ribbon`: a string of length `n` (`1 <= n <= 2*10^5`); every character is `'a'`, `'b'` or `'c'`.
  Position `i` (1-based) is `ribbon[i - 1]`.
- `orders`: a list of `m` queries (`1 <= m <= 2*10^5`), each `[l, r]` with `1 <= l <= r <= n` (1-based, inclusive).
  Queries may repeat and come in any order.
- Return value: a list of `m` Python `int`s; element `j` answers `orders[j]`.
  For a query, take the substring `t = ribbon[l - 1 : r]`. A string is "good" if none of its substrings of length
  at least 2 is a palindrome (reads the same forwards and backwards). One operation replaces one character of `t`
  by any of `'a'`, `'b'`, `'c'`. The answer is the minimum number of operations that turns `t` into a good string
  (0 if `t` is already good; a single character is always good). Queries never modify `ribbon`.

Mapping from the original problem (Codeforces 1555D "Say No to Palindromes", CodeContests `1555_D`):
- Original input: `n m`, then the string `s` (n characters from `abc`), then `m` lines `l r`.
  One call = one input file: `ribbon = s`, `orders[j] = [l, r]` of the `(j+1)`-th query line.
- Original output: one integer per query (the cost of `s[l..r]`); the return value lists them in order.
- The function must not read stdin or print; it only returns the list.
