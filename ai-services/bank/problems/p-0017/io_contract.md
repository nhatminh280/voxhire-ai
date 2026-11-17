# I/O contract — p-0017
Signature: `def solution(n: int, links: list[list[int]], events: list[list[int]]) -> list[int]`

- `n`: number of nodes (towers), labelled `1..n`; the label is also the node's rank (larger label = higher rank).
- `links`: the initial undirected edges, each `[a, b]` with `1 <= a, b <= n`, `a != b`; the order inside a pair is
  arbitrary (`[a, b]` and `[b, a]` are the same edge) and no edge appears twice.
- `events`: processed in order; each is `[1, a, b]` (add edge a-b, guaranteed absent at that moment),
  `[2, a, b]` (remove edge a-b, guaranteed present at that moment; may be written in either order), or `[3]` (query).
- Return value: one integer per `[3]` event, in order (a list of Python `int`; its length = number of `[3]` events).
  For a query: copy the current graph; a node is "vulnerable" if it has at least one edge and ALL its neighbours have
  a larger label; repeatedly remove ALL vulnerable nodes simultaneously together with their edges until none is
  vulnerable; the answer is the number of nodes left. The copy is discarded: queries never change the real graph.

Mapping from the original problem (Codeforces 1549C "Web of Lies", CodeContests `1549_C`):
- Original input: `n m`, then `m` lines `u v` (friendships), then `q`, then `q` lines `1 u v` / `2 u v` / `3`.
  One call = one input file: `links[i]` = the `(i+1)`-th friendship line `[u, v]` as written; `events[j]` = the
  `(j+1)`-th query line as a list of its integers (`[3]` for a type-3 line).
- Original output: one integer per type-3 query; the return value lists them in order.
- Constraints: `1 <= n <= 2*10^5`, `0 <= len(links) <= 2*10^5`, `1 <= len(events) <= 2*10^5`, at least one `[3]`.
  The function must not read stdin or print; it only returns the list.
