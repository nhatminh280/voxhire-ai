function solution(stamps) {
  // Same algorithm as refs/ref_a.py: ranks of the distinct values, Fenwick tree over the ranks seen so far,
  // each clip costs min(earlier strictly smaller, earlier strictly larger). The answer is at most n^2/4 = 10^10 < 2^53.
  const values = Array.from(new Set(stamps)).sort((x, y) => x - y);
  const rank = new Map();
  for (let i = 0; i < values.length; i++) rank.set(values[i], i + 1);
  const m = values.length;
  const bit = new Int32Array(m + 1);
  const same = new Int32Array(m + 1);
  let res = 0;
  for (let ttl = 0; ttl < stamps.length; ttl++) {
    const idx = rank.get(stamps[ttl]);
    let smaller = 0;
    for (let i = idx - 1; i > 0; i &= i - 1) smaller += bit[i];
    const larger = ttl - smaller - same[idx];
    res += smaller < larger ? smaller : larger;
    same[idx] += 1;
    for (let i = idx; i <= m; i += i & -i) bit[i] += 1;
  }
  return res;
}
