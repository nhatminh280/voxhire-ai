function solution(weights) {
  // same algorithm as refs/ref_a.py (converted from solutions/correct/019.py)
  const n = weights.length;
  let s = 0;
  for (const x of weights) s += x;
  if ((s * 2) % n !== 0) return 0;
  const ave = (s * 2) / n;
  const d = new Map();
  for (const x of weights) d.set(x, (d.get(x) || 0) + 1);
  let ans = 0;
  for (const [key, cnt] of d) {
    const other = d.get(ave - key);
    if (other === undefined) continue;
    if (ave - key === key) ans += cnt * (cnt - 1);
    else ans += cnt * other;
  }
  return ans / 2;
}
