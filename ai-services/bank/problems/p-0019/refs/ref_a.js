function solution(clips, segments) {
  // same algorithm as ref_a.py (converted from solutions/correct/018.py): rank by sorted order, count rank breaks
  const n = clips.length;
  const s = clips.slice().sort((x, y) => x - y);
  const indexes = new Map();
  for (let i = 0; i < n; i++) indexes.set(s[i], i);
  let prev = -2;
  let ans = 0;
  for (let i = 0; i < n; i++) {
    const cur = indexes.get(clips[i]);
    if (cur !== prev + 1) ans += 1;
    prev = cur;
  }
  return ans <= segments;
}
