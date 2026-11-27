// same algorithm as refs/ref_a.py (converted from solutions/correct/022.py)
function solution(bundles) {
  let best = 0;
  for (const ch of ["a", "b", "c", "d", "e"]) {
    const vals = new Array(bundles.length);
    for (let k = 0; k < bundles.length; k++) {
      const w = bundles[k];
      let x = 0;
      for (let j = 0; j < w.length; j++) {
        if (w[j] === ch) x++;
      }
      vals[k] = 2 * x - w.length;
    }
    vals.sort((p, q) => q - p);
    let ans = 0;
    let p = 0;
    for (const v of vals) {
      p += v;
      if (p <= 0) break;
      ans++;
    }
    if (ans > best) best = ans;
  }
  return best;
}
