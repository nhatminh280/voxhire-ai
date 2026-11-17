function solution(log) {
  // Walk the log backwards. d.get(v) = the final code of a parcel that holds code v at this point of the log
  // (codes missing from d map to themselves). A re-route [2, x, y] seen backwards makes x end where y ends;
  // an arrival [1, x] seen backwards gets its final code.
  const d = new Map();
  const a = [];
  for (let i = log.length - 1; i >= 0; i--) {
    const e = log[i];
    if (e[0] === 1) {
      const v = d.get(e[1]);
      a.push(v === undefined ? e[1] : v);
    } else {
      const v = d.get(e[2]);
      d.set(e[1], v === undefined ? e[2] : v);
    }
  }
  a.reverse();
  return a;
}
