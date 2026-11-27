// kind: slow
function solution(panel, minArm) {
  // Correct but exponential: list every chevron (tip, arm length >= minArm) that fits on the panel and lies only on lit
  // cells, then try every subset of them (include / exclude search, same order as counting up a bitmask whose highest
  // bit is the last chevron, empty set first) and check whether their union covers every lit cell.
  const n = panel.length;
  const m = panel[0].length;
  let lit = 0;
  for (let r = 0; r < n; r++) for (let c = 0; c < m; c++) if (panel[r][c] === "#") lit++;
  const chevrons = [];
  for (let r = 0; r < n; r++) {
    for (let c = 0; c < m; c++) {
      const top = Math.min(r, c, m - 1 - c);
      for (let d = minArm; d <= top; d++) {
        const cells = [r * m + c];
        for (let h = 1; h <= d; h++) cells.push((r - h) * m + c - h, (r - h) * m + c + h);
        if (cells.every((x) => panel[Math.floor(x / m)][x % m] === "#")) chevrons.push(cells);
      }
    }
  }
  const cover = new Int32Array(n * m);
  let covered = 0;
  function go(t) {
    if (t < 0) return covered === lit;
    if (go(t - 1)) return true;
    for (const x of chevrons[t]) if (cover[x]++ === 0) covered++;
    const ok = go(t - 1);
    for (const x of chevrons[t]) if (--cover[x] === 0) covered--;
    return ok;
  }
  return go(chevrons.length - 1);
}
