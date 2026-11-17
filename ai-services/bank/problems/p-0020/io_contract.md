# I/O contract — p-0020

Signature: `def solution(arrivals: str, manifest: str) -> bool`

- `arrivals`: the string `s` of ONE test case of the original problem; `manifest`: the string `t` of that case.
  Both are Python `str` made only of lowercase English letters `'a'`..`'z'`, each of length 1 to 10^5.
- Return value: `True` if the original program prints `YES` for that test case, `False` if it prints `NO`.

Mapping from the original problem (Codeforces 1553D "Backspace", CodeContests `1553_D`):
- Original input: `q` test cases; each gives the string `s` on one line and the string `t` on the next.
  One call = one test case, with `arrivals` = `s` and `manifest` = `t`, unchanged.
- Original meaning: the characters of `s` are processed from first to last; for each one you either type it
  (append it to the end of the current text) or press Backspace instead of typing it (this removes the last
  character of the current text, or does nothing if the text is empty). The answer is `YES` if some choice
  for every character leaves the current text exactly equal to `t` after the last character, else `NO`.
  In the new statement: "load" = type, "recall" = Backspace, the truck (cab to door) = the current text.
- Constraints: `1 <= len(arrivals) <= 10^5`, `1 <= len(manifest) <= 10^5`; `manifest` may be longer than
  `arrivals`. The original `q <= 10^5` and the total length over all cases `<= 2 * 10^5` disappear in the
  function form (one case per call; `len(arrivals) + len(manifest) <= 2 * 10^5` holds automatically).
- The function must not read stdin or print; it only returns the boolean.
