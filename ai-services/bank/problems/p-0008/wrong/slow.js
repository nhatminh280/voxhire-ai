// kind: slow
function solution(north, south) {
  // Correct but O(m^2): for every crossing planter k of the harvester, the fruit left on each side is summed again from
  // scratch (same idea as wrong/slow.py).
  const m = north.length;
  let best = Infinity;
  for (let k = 0; k < m; k++) {
    let leftNorth = 0; // north planters east of k
    for (let j = k + 1; j < m; j++) leftNorth += north[j];
    let leftSouth = 0; // south planters west of k
    for (let j = 0; j < k; j++) leftSouth += south[j];
    const gleaner = Math.max(leftNorth, leftSouth);
    if (gleaner < best) best = gleaner;
  }
  return best;
}
