function solution(arrivals, manifest) {
  const s = arrivals;
  const t = manifest;
  const n = s.length;
  const m = t.length;
  let i = n - 1;
  let j = m - 1;
  while (i >= 0 && j >= 0) {
    if (s[i] === t[j]) {
      i = i - 1;
      j = j - 1;
    } else {
      i = i - 2;
    }
  }
  return j < 0;
}
