// kind: slow
function solution(camps) {
  // Correct but O(n^2): every target reach k is solved from scratch (same idea as wrong/slow.py).
  const n = camps.length;
  const cnt = new Array(n + 1).fill(0);
  for (let j = 0; j < n; j++) cnt[camps[j]]++;
  const res = [];
  for (let k = 0; k <= n; k++) {
    const spare = [];
    let cost = 0;
    let ok = true;
    for (let v = 0; v < k; v++) {
      if (cnt[v] === 0) {
        if (spare.length === 0) {
          ok = false;
          break;
        }
        cost += v - spare.pop();
      } else {
        for (let r = 1; r < cnt[v]; r++) spare.push(v);
      }
    }
    res.push(ok ? cost + cnt[k] : -1);
  }
  return res;
}
