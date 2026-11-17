// Same algorithm as refs/ref_a.py (converted from solutions/correct/023.py).
// Every value stays an exact integer below 2^53: prefix sums <= 2*10^14, cap <= 10^15.
function floorDiv(p, q) {
  // q > 0; exact floor of p / q for |p| < 2^53 (the float quotient is corrected by integer checks)
  let r = Math.floor(p / q);
  while (r * q > p) r -= 1;
  while ((r + 1) * q <= p) r += 1;
  return r;
}

function solution(setpoints, cap) {
  const l = Float64Array.from(setpoints).sort();
  const n = l.length;
  const m = l[0];
  l[0] = 0;
  for (let i = 1; i < n; i++) l[i] += l[i - 1];
  let ans = Infinity;
  for (let i = 0; i < n; i++) {
    const a = floorDiv(cap - l[i], n - i);
    const cost = a >= m ? n - i - 1 : m - a + n - i - 1;
    if (cost < ans) ans = cost;
  }
  return ans;
}
