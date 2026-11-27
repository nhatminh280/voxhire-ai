function solution(panel, minArm) {
  // same algorithm as refs/ref_a.py (converted from solutions/correct/018.py): mark the maximal chevron of every lit tip
  // whose arm length reaches minArm, then every lit cell must be marked.
  const b = panel;
  const n = b.length;
  const m = b[0].length;
  const k = minArm;
  const vis = [];
  for (let i = 0; i < n; i++) vis.push(new Array(m).fill(false));
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < m; j++) {
      if (b[i][j] !== "#") continue;
      let c = 0;
      while (i - c >= 0 && j - c >= 0 && j + c < m) {
        if (b[i - c][j - c] === "#" && b[i - c][j + c] === "#") c++;
        else break;
      }
      if (c >= k + 1) {
        c = 0;
        while (i - c >= 0 && j - c >= 0 && j + c < m) {
          if (b[i - c][j - c] === "#" && b[i - c][j + c] === "#") {
            vis[i - c][j - c] = true;
            vis[i - c][j + c] = true;
            c++;
          } else break;
        }
      }
    }
  }
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < m; j++) {
      if (!vis[i][j] && b[i][j] === "#") return false;
    }
  }
  return true;
}
