function solution(camps) {
  // same algorithm as refs/ref_a.py (converted from solutions/correct/001.py)
  // fre[v]: climbers at camp v; answer[k] = cost to fill every gap below k + fre[k].
  // Gaps are filled left to right with the closest spare climber below (top of a stack of spares).
  const n = camps.length;
  const fre = new Array(n + 1).fill(0);
  for (let j = 0; j < n; j++) fre[camps[j]]++;
  const ans = new Array(n + 1).fill(-1);
  const stk = [];
  let cost = 0; // at most about n^2 / 2 = 2e10 < 2^53
  for (let i = 0; i <= n; i++) {
    ans[i] = cost + fre[i];
    if (fre[i] > 0) {
      for (let r = 1; r < fre[i]; r++) stk.push(i);
    } else {
      if (stk.length === 0) break;
      cost += i - stk.pop();
    }
  }
  return ans;
}
