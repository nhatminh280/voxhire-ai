// kind: slow
function solution(arrivals, manifest) {
  // correct but O(n * m): dynamic programming over (manifest prefix, position of its last kept crate).
  // Kept crates p1 < ... < pm need arrivals[pk] === manifest[k], even gaps between them and an even
  // tail after the last one; anything before p1 can be recalled away.
  const s = arrivals;
  const t = manifest;
  const n = s.length;
  const m = t.length;
  let prev = new Uint8Array(n);
  for (let i = 0; i < n; i++) prev[i] = s[i] === t[0] ? 1 : 0;
  for (let k = 1; k < m; k++) {
    const c = t[k];
    const cur = new Uint8Array(n);
    const seen = [0, 0];
    for (let i = 0; i < n; i++) {
      if (s[i] === c && seen[(i + 1) % 2]) cur[i] = 1;
      if (prev[i]) seen[i % 2] = 1;
    }
    prev = cur;
  }
  for (let i = 0; i < n; i++) {
    if (prev[i] && (n - 1 - i) % 2 === 0) return true;
  }
  return false;
}
