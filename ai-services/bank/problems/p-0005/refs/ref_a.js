// same algorithm as refs/ref_a.py (converted from solutions/correct/032.py)
function solution(shelves, scans) {
  const n = shelves.length;
  const reversed = shelves.split("").reverse().join("");
  for (let i = 0; i < n; i++) {
    // shelves[0..i-1] + shelves[i], shelves[i-1], ..., shelves[0]  (Python: shelves[:i] + shelves[i::-1])
    const walk = shelves.slice(0, i) + reversed.slice(n - 1 - i);
    if (walk.includes(scans)) return true;
  }
  return false;
}
