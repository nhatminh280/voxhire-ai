// same algorithm as refs/ref_a.py (converted from solutions/correct/038.py)
function solution(layout) {
  const n = layout.length;
  const m = layout[0].length;
  const a = layout.map((row) => row.split(""));

  // a free tile next to a tile already known to be safe is safe iff at most one of its
  // free neighbours is still unresolved (veto that one; every other exit leads somewhere safe)
  function chk(x, y) {
    if (a[x][y] !== ".") return false;
    let dg = 0;
    if (x + 1 < n && a[x + 1][y] === ".") dg++;
    if (x - 1 >= 0 && a[x - 1][y] === ".") dg++;
    if (y + 1 < m && a[x][y + 1] === ".") dg++;
    if (y - 1 >= 0 && a[x][y - 1] === ".") dg++;
    if (dg < 2) a[x][y] = "*";
    return dg < 2;
  }

  const qx = [];
  const qy = [];
  for (let i = 0; i < n; i++) {
    const j = layout[i].indexOf("C");
    if (j >= 0) {
      qx.push(i);
      qy.push(j);
      break;
    }
  }
  let head = 0;
  while (head < qx.length) {
    const x = qx[head];
    const y = qy[head];
    head++;
    if (x + 1 < n && chk(x + 1, y)) { qx.push(x + 1); qy.push(y); }
    if (x - 1 >= 0 && chk(x - 1, y)) { qx.push(x - 1); qy.push(y); }
    if (y + 1 < m && chk(x, y + 1)) { qx.push(x); qy.push(y + 1); }
    if (y - 1 >= 0 && chk(x, y - 1)) { qx.push(x); qy.push(y - 1); }
  }
  return a.map((row) => row.join(""));
}
