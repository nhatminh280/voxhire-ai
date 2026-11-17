// same algorithm as refs/ref_a.py (converted from solutions/correct/010.py)
function solution(lanterns) {
  const s = lanterns;
  const n = s.length;
  let ans = Infinity;
  for (const char of new Set(s)) {
    let l = 0;
    let r = n - 1;
    let pans = 0;
    while (l < r) {
      if (s[l] === s[r]) {
        l++;
        r--;
      } else if (s[l] === char) {
        l++;
        pans++;
      } else if (s[r] === char) {
        r--;
        pans++;
      } else {
        pans = Infinity;
        break;
      }
    }
    if (pans < ans) ans = pans;
  }
  return ans === Infinity ? -1 : ans;
}
