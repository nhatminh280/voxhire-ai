# I/O contract — p-0015

Signature: `def solution(n: int, broken_claims: list[list[int]], healthy_claims: list[list[int]]) -> int`

- `n`: the number of players `n` of ONE test case of the original problem (players are numbered `1..n`).
- `broken_claims`: every original comment `i j imposter` of that case, as the pair `[i, j]` (player `i` says player `j` is an imposter).
- `healthy_claims`: every original comment `i j crewmate` of that case, as the pair `[i, j]` (player `i` says player `j` is a crewmate).
  Each list keeps the relative order of the original lines; `m = len(broken_claims) + len(healthy_claims)`. Either list may be empty.
  Every pair is a Python list of two `int`s with `1 ≤ i, j ≤ n` and `i ≠ j`; pairs may repeat, also across the two lists.
- Return value: the single integer the original program prints for that case: the maximum possible number of imposters,
  or `-1` if the comments contradict each other (a Python `int` in `{-1} ∪ [1, n]`).

Mapping from the original problem (Codeforces 1594D "The Number of Imposters", CodeContests `1594_D`):
- Original input: `t` test cases; each gives `n m`, then `m` lines `i j c` with `c` ∈ {`imposter`, `crewmate`}. One call = one test case.
- Semantics: every player is exactly one of imposter / crewmate. A crewmate always tells the truth, an imposter always lies, so
  comment `i j c` is true when `i` is a crewmate and false when `i` is an imposter. An assignment of roles to ALL `n` players is
  valid if every comment satisfies this; players mentioned in no comment may take either role. Answer = the maximum number of
  imposters over all valid assignments, or `-1` if there is no valid assignment.
- Constraints: `1 ≤ n ≤ 2·10^5`, `0 ≤ m ≤ 5·10^5` (the original sum-of-n / sum-of-m bounds become bounds of a single call).
- The function must not read stdin or print; it only returns the integer. (The statement shown to candidates calls players
  "sensors", imposters "broken", crewmates "healthy" and comments "claims"/"verdicts".)
