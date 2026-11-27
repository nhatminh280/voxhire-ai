# I/O contract — p-0025

Signature: `def solution(forecasts: list[str]) -> list[int]`

- `forecasts`: ALL `t` test cases of ONE original input, in the original order; `t = len(forecasts)`, `1 ≤ t ≤ 1000`.
  Each element is a Python `str` of exactly 10 characters, each `'1'`, `'0'` or `'?'` (forecasts may repeat).
- Return value: a Python `list` of `t` ints; element `i` is the integer the original program prints for test case `i + 1`
  (always between 1 and 10).

Mapping from the original problem (Codeforces 1553C "Penalty", CodeContests `1553_C`):
- Original input: `t`, then `t` lines with a string `s` each. Unlike most packages, one call = the WHOLE original input
  (a case has a fixed size of 10, so `t` is the only size parameter): `forecasts[i]` = the string `s` of case `i + 1`.
- Original output: one integer per case, in order → the returned list, in the same order.
- Meaning (unchanged): character `j` (1-based) is the prediction for kick `j`; odd kicks belong to the first team, even
  kicks to the second; `'1'` = scored, `'0'` = missed, `'?'` = either. The phase stops after kick `j` as soon as one team
  has strictly more goals than the other team could reach with all of its remaining kicks; otherwise it lasts 10 kicks.
  The referee ignores the predictions. The answer is the minimum, over all ways to resolve the `'?'`, of the number of kicks.
- The function must not read stdin or print; it only returns the list.
