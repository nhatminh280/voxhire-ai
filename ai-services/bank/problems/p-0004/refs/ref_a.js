// same algorithm as refs/ref_a.py (converted from solutions/correct/030.py)
function solution(flowers) {
  const l = new Array(26).fill(0);
  for (let i = 0; i < flowers.length; i++) {
    const k = flowers.charCodeAt(i) - 97;
    l[k]++;
  }
  let ans = 0;
  for (let i = 0; i < l.length; i++) {
    ans = ans + Math.min(l[i], 2);
  }
  ans = Math.floor(ans / 2);
  return ans;
}
