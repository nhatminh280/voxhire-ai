function solution(a) {
  // same algorithm as refs/ref_a.py (converted from solutions/correct/009.py)
  const MOD = 998244353;
  const n = a.length;
  // dp1[m]: smooth sequences with MEX m whose elements are exactly 0..m-1 (dp1[0] = 1 is the empty sequence)
  // dp2[m]: smooth sequences with MEX m that also contain m + 1
  const dp1 = new Array(n + 2).fill(0);
  const dp2 = new Array(n + 2).fill(0);
  dp1[0] = 1;
  for (let k = 0; k < n; k++) {
    const i = a[k];
    dp1[i + 1] = (dp1[i + 1] * 2 + dp1[i]) % MOD; // < 3 * MOD < 2^53
    if (i > 0) {
      dp2[i - 1] = (dp2[i - 1] * 2 + dp1[i - 1]) % MOD;
    }
    dp2[i + 1] = (dp2[i + 1] * 2) % MOD;
  }
  let s = 0;
  for (let m = 0; m < n + 2; m++) {
    s = (s + dp1[m] + dp2[m]) % MOD;
  }
  return (s - 1 + MOD) % MOD;
}
