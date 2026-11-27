// kind: slow
function solution(left, right) {
  // correct but exponential: depth-first enumeration of every forward route (one position per step,
  // either row), with an explicit stack and WITHOUT remembering planks that were already explored.
  const rows = [left, right];
  const n = left.length;
  const stack = [[0, 0]];
  while (stack.length > 0) {
    const [r, i] = stack.pop();
    if (r === 1 && i === n - 1) return true;
    if (i + 1 < n) {
      for (const nr of [1, 0]) {
        if (rows[nr][i + 1] === "0") stack.push([nr, i + 1]);
      }
    }
  }
  return false;
}
