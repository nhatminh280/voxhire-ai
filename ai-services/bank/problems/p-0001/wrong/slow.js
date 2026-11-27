// kind: slow
function solution(weights) {
  // correct but O(n^2): checks every pair of positions
  const n = weights.length;
  let s = 0;
  for (const x of weights) s += x;
  if ((s * 2) % n !== 0) return 0;
  const target = (s * 2) / n;
  let count = 0;
  for (let i = 0; i < n; i++) {
    const need = target - weights[i];
    for (let j = i + 1; j < n; j++) {
      if (weights[j] === need) count++;
    }
  }
  return count;
}
