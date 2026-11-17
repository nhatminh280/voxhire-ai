// kind: slow
function solution(lanterns) {
  // correct but O(n^2): for every colour, after each removal restart the symmetry check from both ends
  // (find the outermost mismatched pair again with a fresh scan) and rebuild the array
  let best = -1;
  const colours = Array.from(new Set(lanterns)).sort();
  for (const c of colours) {
    let cur = lanterns.split("");
    let removed = 0;
    for (;;) {
      let i = 0;
      let j = cur.length - 1;
      while (i < j && cur[i] === cur[j]) {
        i++;
        j--;
      }
      if (i >= j) break;
      if (cur[i] === c) {
        cur = cur.slice(0, i).concat(cur.slice(i + 1));
      } else if (cur[j] === c) {
        cur = cur.slice(0, j).concat(cur.slice(j + 1));
      } else {
        removed = -1;
        break;
      }
      removed++;
    }
    if (removed >= 0 && (best < 0 || removed < best)) best = removed;
  }
  return best;
}
