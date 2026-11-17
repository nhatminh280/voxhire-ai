function solution(north, south) {
  // same algorithm as refs/ref_a.py (converted from solutions/correct/020.py)
  const m = north.length;
  // harvester crosses at planter 0: the gleaner can take north[1..m-1] (south[0..-1] is empty)
  let top = 0; // north planters east of the crossing
  for (let i = 1; i < m; i++) top += north[i];
  let bottom = 0; // south planters west of the crossing
  let answer = top;
  for (let i = 0; i < m - 1; i++) {
    // crossing moves from planter i to planter i + 1
    top -= north[i + 1];
    bottom += south[i];
    answer = Math.min(answer, Math.max(top, bottom));
  }
  return answer;
}
