# I/O contract — p-0011

Signature: `def solution(books: list[list[int]]) -> int`

- `books`: the `n` caves of ONE test case of the original problem, in the original order; `n = len(books)`.
  `books[i]` is the list of armor values of cave `i`, in the order the monsters must be fought, so
  `k_i = len(books[i])` and `books[i][j]` = `a_{i, j+1}` (0-based here, 1-based in the original).
  Every element is a Python `int` with `1 ≤ books[i][j] ≤ 10^9`; values may repeat; no list is empty.
- Return value: the single integer the original program prints for that test case (a Python `int`,
  between `2` and `10^9 + 1`).

Mapping from the original problem (Codeforces 1561C "Deep Down Below", CodeContests `1561_C`):
- Original input: `t` test cases; each gives `n`, then `n` lines `k_i a_{i,1} ... a_{i,k_i}`. One call = one test case.
- Original output: per test case, the smallest starting power such that the hero can enter every cave exactly once,
  in some order of his choice, and beat every monster. Inside a cave the monsters are fought strictly in the given
  order and the hero cannot leave a cave before fighting all of them. The hero beats a monster iff his current power
  is strictly greater than its armor; each beaten monster raises his power by 1; failing any fight loses the game.
- Constraints: `1 ≤ n ≤ 10^5`, `1 ≤ k_i ≤ 10^5`, `1 ≤ a_{i,j} ≤ 10^9`; the original "sum of k_i over all test cases
  ≤ 10^5" becomes `sum(len(books[i])) ≤ 10^5` for a single call (there is no `t` in the function form).
- The function must not read stdin or print; it only returns the integer. (The problem statement shown to candidates
  calls caves "books", monsters "chapters", armor "difficulty" and power "reading level".)
