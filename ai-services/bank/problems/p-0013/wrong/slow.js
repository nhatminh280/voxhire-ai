// kind: slow
function solution(events, need) {
  // Correct but O(n * answer): tries every timer length d = 1, 2, 3, ... and recomputes the lit time each time
  // (same idea as wrong/slow.py: linear scan instead of a binary search over d).
  const n = events.length;
  let d = 0;
  for (;;) {
    d += 1;
    let lit = d; // the last detection keeps the lamp on for the full d minutes
    for (let i = 0; i + 1 < n; i++) {
      const gap = events[i + 1] - events[i];
      lit += gap < d ? gap : d;
    }
    if (lit >= need) return d;
  }
}
