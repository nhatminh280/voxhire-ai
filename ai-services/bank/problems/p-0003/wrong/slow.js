// kind: slow
function solution(a) {
  // Correct but O(n * max(a)): for every element, every MEX state is visited (same idea as wrong/slow.py).
  // A[m]: smooth sequences with MEX m whose elements are exactly 0..m-1 (A[0] = 1 is the empty sequence).
  // B[m]: smooth sequences with MEX m that also contain m + 1.
  const MOD = 998244353;
  let mx = 0;
  for (const x of a) if (x > mx) mx = x;
  const size = mx + 3;
  let A = new Array(size).fill(0);
  let B = new Array(size).fill(0);
  A[0] = 1;
  for (const x of a) {
    const nA = A.slice();
    const nB = B.slice();
    for (let m = 0; m < size - 1; m++) {
      const ca = A[m];
      const cb = B[m];
      if (ca) {
        if (x === m) nA[m + 1] = (nA[m + 1] + ca) % MOD;
        else if (x === m - 1) nA[m] = (nA[m] + ca) % MOD;
        else if (x === m + 1) nB[m] = (nB[m] + ca) % MOD;
      }
      if (cb && (x === m - 1 || x === m + 1)) nB[m] = (nB[m] + cb) % MOD;
    }
    A = nA;
    B = nB;
  }
  let s = 0;
  for (let m = 0; m < size; m++) s = (s + A[m] + B[m]) % MOD;
  return (s - 1 + MOD) % MOD;
}
