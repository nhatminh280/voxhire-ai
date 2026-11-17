// kind: slow
function solution(bundles) {
  // correct but O(n^2): selection sort of the surpluses for every candidate, then the longest positive prefix
  const n = bundles.length;
  let best = 0;
  for (const ch of "abcde") {
    const vals = new Array(n);
    for (let k = 0; k < n; k++) {
      const w = bundles[k];
      let x = 0;
      for (let j = 0; j < w.length; j++) if (w[j] === ch) x++;
      vals[k] = 2 * x - w.length;
    }
    for (let i = 0; i < n; i++) {
      let j = i;
      for (let k = i + 1; k < n; k++) if (vals[k] > vals[j]) j = k;
      const tmp = vals[i];
      vals[i] = vals[j];
      vals[j] = tmp;
    }
    let total = 0;
    let taken = 0;
    for (const v of vals) {
      if (total + v <= 0) break;
      total += v;
      taken++;
    }
    if (taken > best) best = taken;
  }
  return best;
}
