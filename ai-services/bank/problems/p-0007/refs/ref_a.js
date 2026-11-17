// same algorithm as refs/ref_a.py (converted from solutions/correct/012.py)
function solution(aisle, picks) {
  const d = {};
  for (let i = 0; i < 26; i++) {
    d[aisle[i]] = i;
  }
  let ans = 0;
  for (let i = 0; i < picks.length - 1; i++) {
    ans += Math.abs(d[picks[i + 1]] - d[picks[i]]);
  }
  return ans;
}
