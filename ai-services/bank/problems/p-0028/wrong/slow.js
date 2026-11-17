// kind: slow
// Correct but exponential: for k = 0, 1, 2, ... try every set of k slots (combinations in lexicographic order); the picked
// crates can only make the row tidy when they go back in alphabetical order over the picked slots, so test that arrangement.
function isTidy(row) {
  for (let i = 0; i + 1 < row.length; i++) {
    if (row[i] > row[i + 1]) return false;
  }
  return true;
}

function solution(crates) {
  const n = crates.length;
  for (let k = 0; k <= n; k++) {
    const idx = [];
    for (let i = 0; i < k; i++) idx.push(i);
    while (true) {
      const row = crates.split("");
      const picked = idx.map((i) => crates[i]).sort();
      for (let j = 0; j < k; j++) row[idx[j]] = picked[j];
      if (isTidy(row)) return k;
      let p = k - 1;
      while (p >= 0 && idx[p] === n - k + p) p--;
      if (p < 0) break;
      idx[p] += 1;
      for (let q = p + 1; q < k; q++) idx[q] = idx[q - 1] + 1;
    }
  }
  return n;
}
