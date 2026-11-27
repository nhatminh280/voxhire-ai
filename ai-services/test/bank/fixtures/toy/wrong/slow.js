// kind: slow
function solution(a) {
  const n = a.length;
  let best = a[0];
  for (let i = 0; i < n; i++) {
    for (let j = i; j < n; j++) {
      let total = 0;
      for (let r = 0; r < 4; r++) {
        total = 0;
        for (let k = i; k <= j; k++) total += a[k];
      }
      if (total > best) best = total;
    }
  }
  return best;
}
