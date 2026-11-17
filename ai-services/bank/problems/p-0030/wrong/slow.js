// kind: slow
function solution(log) {
  // Direct simulation: every re-route scans the whole belt. O(q * k).
  const belt = [];
  for (const e of log) {
    if (e[0] === 1) {
      belt.push(e[1]);
    } else {
      const x = e[1];
      const y = e[2];
      for (let i = 0; i < belt.length; i++) {
        if (belt[i] === x) belt[i] = y;
      }
    }
  }
  return belt;
}
