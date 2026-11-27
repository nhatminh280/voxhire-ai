// kind: slow
function solution(loads) {
  // Correct but O(n * (k + 1)) = O(n^2) in the worst case: run the passes one by one until a pass changes nothing
  // (k = answer, up to n - 1 for a strictly decreasing train). Same idea as wrong/slow.py.
  let train = loads.slice();
  const n = train.length;
  let passes = 0;
  for (;;) {
    const w = train[n - 1];
    const stay = [];
    const moved = [];
    for (let i = 0; i < n; i++) {
      if (train[i] <= w) stay.push(train[i]);
      else moved.push(train[i]);
    }
    if (moved.length === 0) return passes;
    const nxt = stay.concat(moved);
    let same = true;
    for (let i = 0; i < n; i++) {
      if (nxt[i] !== train[i]) {
        same = false;
        break;
      }
    }
    if (same) return passes;
    train = nxt;
    passes += 1;
  }
}
