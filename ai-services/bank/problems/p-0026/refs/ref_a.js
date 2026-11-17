function solution(ribbon, orders) {
  // dp[c][i] = mismatches among the first i stripes against ordering c of "abc" repeated with period 3
  // (aligned to position 0 of the whole ribbon); an order [l, r] costs min over c of dp[c][r] - dp[c][l - 1].
  const types = ["abc", "acb", "bac", "bca", "cab", "cba"];
  const n = ribbon.length;
  const dp = [];
  for (let c = 0; c < 6; c++) {
    const ty = types[c];
    const row = new Int32Array(n + 1);
    let acc = 0;
    for (let i = 0; i < n; i++) {
      if (ribbon[i] !== ty[i % 3]) acc += 1;
      row[i + 1] = acc;
    }
    dp.push(row);
  }
  const out = new Array(orders.length);
  for (let k = 0; k < orders.length; k++) {
    const l = orders[k][0];
    const r = orders[k][1];
    let best = r - l + 1;
    for (let c = 0; c < 6; c++) {
      const v = dp[c][r] - dp[c][l - 1];
      if (v < best) best = v;
    }
    out[k] = best;
  }
  return out;
}
