# I/O contract — p-0021
Signature: `def solution(scores: list[list[int]]) -> int`

- `scores`: a rectangular table of `m` rows and `n` columns (`m = len(scores)`, `n = len(scores[0])`, every row has
  length `n`). Row `i` is agency (shop) `i`, column `j` is language (friend) `j`; `scores[i][j]` is the value that
  column `j` receives when it is served by row `i`.
- An assignment gives every column `j` exactly one row `r(j)`; one row may serve any number of columns. It is allowed
  only if the number of DISTINCT rows used, `len({r(0), ..., r(n-1)})`, is at most `n - 1`.
- Value of an assignment: `min(scores[r(j)][j] for j in range(n))`.
- Return value: the maximum value over all allowed assignments, as a Python `int`.
- The function must not modify `scores`, read stdin or print.

Mapping from the original problem (Codeforces 1619D "New Year's Problem", CodeContests `1619_D`):
- Original input: `t`, then per case an empty line, a line `m n`, then `m` lines of `n` integers `p_ij`
  (row = shop `i`, column = friend `j`). One call = one case: `scores[i][j] = p_{i+1, j+1}`, rows in input order.
- Original output: one integer per case (the maximum possible minimum joy) = the return value.
- Constraints: `n >= 2`, `m >= 1`, `2 <= m*n <= 10^5`, `1 <= scores[i][j] <= 10^9`.
