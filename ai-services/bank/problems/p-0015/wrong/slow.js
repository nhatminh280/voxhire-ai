// kind: slow
function solution(n, broken_claims, healthy_claims) {
  // Correct but O(n^2 + m): "quick-find" grouping with parity (same idea as wrong/slow.py). label[x] names the group of
  // sensor x and side[x] is its state relative to the group; every merge relabels by scanning ALL n sensors.
  const label = new Int32Array(n + 1);
  for (let x = 0; x <= n; x++) label[x] = x;
  const side = new Uint8Array(n + 1);
  const claims = [];
  for (const [a, b] of broken_claims) claims.push([a, b, 1]);
  for (const [a, b] of healthy_claims) claims.push([a, b, 0]);
  for (const [a, b, d] of claims) {
    const la = label[a];
    const lb = label[b];
    if (la === lb) {
      if ((side[a] ^ side[b]) !== d) return -1;
      continue;
    }
    const flip = side[a] ^ side[b] ^ d;
    for (let x = 1; x <= n; x++) {
      if (label[x] === lb) {
        label[x] = la;
        side[x] ^= flip;
      }
    }
  }
  const zeros = new Int32Array(n + 1);
  const ones = new Int32Array(n + 1);
  for (let x = 1; x <= n; x++) {
    if (side[x]) ones[label[x]]++;
    else zeros[label[x]]++;
  }
  let r = 0;
  for (let g = 1; g <= n; g++) r += Math.max(zeros[g], ones[g]);
  return r;
}
