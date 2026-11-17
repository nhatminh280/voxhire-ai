// kind: slow
// Correct but O(n^2): same greedy as the reference (lower the smallest setpoint, then copy it onto the largest ones),
// but for every number of copies the sum of the untouched setpoints is recomputed from scratch (no prefix sums).
function floorDiv(p, q) {
  let r = Math.floor(p / q);
  while (r * q > p) r -= 1;
  while ((r + 1) * q <= p) r += 1;
  return r;
}

function solution(setpoints, cap) {
  const b = setpoints.slice().sort((x, y) => x - y);
  const n = b.length;
  const low = b[0];
  let best = Infinity;
  for (let copies = 0; copies < n; copies++) {
    let kept = 0;
    for (let j = 1; j < n - copies; j++) kept += b[j];
    const group = copies + 1;
    const x = floorDiv(cap - kept, group);
    const cost = copies + (x < low ? low - x : 0);
    if (cost < best) best = cost;
  }
  return best;
}
