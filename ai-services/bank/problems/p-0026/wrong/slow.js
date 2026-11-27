// kind: slow
function solution(ribbon, orders) {
  // correct but O(m * n): no prefix sums; for every order, compare the piece stripe by stripe with each of the
  // 6 period-3 orderings of "abc" and keep the smallest number of mismatches
  const types = ["abc", "acb", "bac", "bca", "cab", "cba"];
  const out = [];
  for (let k = 0; k < orders.length; k++) {
    const l = orders[k][0];
    const r = orders[k][1];
    let best = r - l + 1;
    for (let c = 0; c < 6; c++) {
      const ty = types[c];
      let cnt = 0;
      for (let i = l - 1; i < r; i++) {
        if (ribbon[i] !== ty[i % 3]) cnt += 1;
      }
      if (cnt < best) best = cnt;
    }
    out.push(best);
  }
  return out;
}
