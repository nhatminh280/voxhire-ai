// kind: slow
function solution(layout) {
  // fixed-point iteration: sweep the whole floor again and again, marking every free tile that touches a safe tile
  // and has at most one unresolved free neighbour, until a sweep changes nothing. O((n*m)^2) on long chains.
  const n = layout.length;
  const m = layout[0].length;
  const a = layout.map((row) => row.split(""));
  const dx = [1, -1, 0, 0];
  const dy = [0, 0, 1, -1];
  let changed = true;
  while (changed) {
    changed = false;
    for (let i = 0; i < n; i++) {
      for (let j = 0; j < m; j++) {
        if (a[i][j] !== ".") continue;
        let free = 0;
        let safe = 0;
        for (let d = 0; d < 4; d++) {
          const x = i + dx[d];
          const y = j + dy[d];
          if (x >= 0 && x < n && y >= 0 && y < m) {
            const ch = a[x][y];
            if (ch === ".") free++;
            else if (ch !== "#") safe++;
          }
        }
        if (safe > 0 && free <= 1) {
          a[i][j] = "*";
          changed = true;
        }
      }
    }
  }
  return a.map((row) => row.join(""));
}
