# I/O contract — p-0002

Signature: `def solution(bundles: list[str]) -> int`

- `bundles`: the `n` words of ONE test case of the original problem, in the original order; `n = len(bundles)`.
  Each element is a non-empty Python `str` made only of the letters `a`, `b`, `c`, `d`, `e`.
- Return value: the single integer the original program prints for that test case (a non-negative Python `int`,
  at most `n`).

Mapping from the original problem (Codeforces 1551C "Interesting Story", CodeContests `1551_C`):
- Original input: `t` test cases; each gives `n`, then `n` lines with one word each. One call = one test case,
  with `bundles[i]` = the `(i+1)`-th word of that case (0-based here, 1-based in the original).
- Original output: per test case, the maximum number of words that can be chosen (a subset of the positions,
  each position used at most once; equal words at different positions are different words) such that, counting
  letters over all chosen words together, some letter occurs strictly more times than all other letters combined.
  If no non-empty choice satisfies this, the answer is `0`.
- Constraints: `1 ≤ n ≤ 2·10^5`; total length of all words `≤ 4·10^5` (the original "sum over all test cases"
  bounds become bounds for a single call; there is no `t` in the function form).
- The function must not read stdin or print; it only returns the count. `bundles` must not be assumed sorted, and
  duplicates may occur.
