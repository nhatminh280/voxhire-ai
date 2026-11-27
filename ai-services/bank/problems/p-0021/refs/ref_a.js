function solution(scores) {
  const n = scores[0].length;
  const fvals = new Array(n).fill(0);
  let seconds = 0;
  for (const row of scores) {
    for (let i = 0; i < n; i++) {
      if (row[i] > fvals[i]) fvals[i] = row[i];
    }
    const srt = row.slice().sort((a, b) => a - b);
    if (srt[n - 2] > seconds) seconds = srt[n - 2];
  }
  let best = fvals[0];
  for (let i = 1; i < n; i++) {
    if (fvals[i] < best) best = fvals[i];
  }
  return Math.min(seconds, best);
}
