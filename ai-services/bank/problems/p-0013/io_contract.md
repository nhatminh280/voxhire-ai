# I/O contract — p-0013

Signature: `def solution(events: list[int], need: int) -> int`

- `events`: the `n` integers `a_1, ..., a_n` of ONE test case of the original problem, in the original order;
  `n = len(events)`, `1 ≤ n ≤ 100`. Every element is a Python `int` with `1 ≤ events[i] ≤ 10^9`, and the list is
  strictly increasing (`events[i] < events[i+1]`).
- `need`: the integer `h` of that test case, a Python `int` with `1 ≤ need ≤ 10^18` (beyond 32-bit and beyond 2^53 − 1).
- Return value: the single integer the original program prints for that test case, a Python `int` (at least 1; it can be
  as large as `10^18`).

Mapping from the original problem (Codeforces 1613C "Poisoned Dagger", CodeContests `1613_C`):
- Original input: `t` test cases; each gives a line `n h`, then a line with `n` integers `a_1 < ... < a_n`. One call = one
  test case, with `events[i]` = `a_{i+1}` (0-based here, 1-based in the original) and `need` = `h`.
- Original output: per test case, the minimum positive integer `k` such that the total damage is at least `h`, where an attack at
  second `a_i` starts an effect dealing 1 damage in each of the seconds `a_i, ..., a_i + k − 1`, and a new attack cancels the
  running effect and starts a fresh one (each second deals damage at most once). The battle is long enough that the effect of
  the last attack always runs to completion. The function returns that `k`.
- Constraints: `1 ≤ n ≤ 100`, `1 ≤ h ≤ 10^18`, `1 ≤ a_i ≤ 10^9`, `a_i < a_{i+1}` (the original `t ≤ 1000` disappears: there
  is no `t` in the function form).
- The function must not read stdin or print; it only returns the integer.
