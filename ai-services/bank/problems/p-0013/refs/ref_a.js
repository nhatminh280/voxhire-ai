function solution(events, need) {
  // same algorithm as refs/ref_a.py (converted from solutions/correct/002.py): binary search on the timer length d.
  // BigInt arithmetic: need goes up to 10^18 (beyond 2^53 - 1), so the pipeline drops JavaScript for this problem;
  // the code is still exact for every input that JavaScript can represent.
  const n = events.length;
  const H = BigInt(need);
  const a = events.map((x) => BigInt(x));
  let ng = 0n;
  let ok = H;
  while (ok - ng > 1n) {
    const mid = (ok + ng) >> 1n;
    let s = 0n;
    for (let i = 0; i < n; i++) {
      if (i + 1 === n) {
        s += mid; // last detection: the lamp stays on for the full d minutes
      } else {
        const gap = a[i + 1] - a[i];
        s += gap > mid ? mid : gap;
      }
    }
    if (s >= H) ok = mid;
    else ng = mid;
  }
  return Number(ok);
}
