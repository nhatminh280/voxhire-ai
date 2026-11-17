// kind: slow
function solution(scores) {
  // correct, but tries every candidate answer one by one (ascending) instead of binary searching:
  // O(D * m * n) with D distinct values, i.e. up to O((m*n)^2)
  const n = scores[0].length;
  function feasible(x) {
    const covered = new Array(n).fill(false);
    let double = false;
    for (const row of scores) {
      let cnt = 0;
      for (let j = 0; j < n; j++) {
        if (row[j] >= x) {
          covered[j] = true;
          cnt++;
        }
      }
      if (cnt >= 2) double = true;
    }
    return double && covered.every((c) => c);
  }
  const set = new Set();
  for (const row of scores) for (const v of row) set.add(v);
  const values = Array.from(set).sort((a, b) => a - b);
  let best = values[0];
  for (const x of values) {
    if (feasible(x)) best = x;
    else break;
  }
  return best;
}
