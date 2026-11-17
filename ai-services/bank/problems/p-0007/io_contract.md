# I/O contract — p-0007

Signature: `def solution(aisle: str, picks: str) -> int`

- `aisle`: the keyboard line of ONE test case of the original problem, unchanged; a Python `str` of length exactly 26
  in which every lowercase Latin letter `a`..`z` appears exactly once. `aisle[i]` is the key at position `i`
  (0-based here; the original numbers the keys 1..26 from left to right).
- `picks`: the word `s` of the same test case, unchanged; a non-empty Python `str` of length at most 50, made only of
  lowercase Latin letters `a`..`z`. The same letter may occur many times, also consecutively.
- Return value: the single integer the original program prints for that test case (a non-negative Python `int`).

Mapping from the original problem (Codeforces 1607A "Linear Keyboard", CodeContests `1607_A`):
- Original input: `t` test cases (`1 ≤ t ≤ 1000`); each test case is two lines: the keyboard, then the word `s`.
  One call = one test case, with `aisle` = keyboard and `picks` = `s`. There is no `t` in the function form.
- Original output: per test case, one line with the minimal time needed to type `s` on that keyboard. The function
  returns that number.
- Story mapping used in the rewritten statement: key = bin in a warehouse aisle, letter = bin label, typing the word =
  a robot stopping at the bins in order, time = metres driven.
- Constraints: `len(aisle) = 26`, a permutation of `a`..`z`; `1 ≤ len(picks) ≤ 50`, only `a`..`z`.
- The function must not read stdin or print; it only returns the integer.
