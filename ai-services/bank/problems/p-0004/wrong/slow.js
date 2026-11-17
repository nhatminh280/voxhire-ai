// kind: slow
function solution(flowers) {
  // correct but exponential: try every way to put each flower in bouquet 1, bouquet 2 or nowhere
  // (skipping a bouquet that already holds that species), keep the best split with equal sizes
  const n = flowers.length;
  let best = 0;
  function go(i, one, two, c1, c2) {
    if (i === n) {
      if (c1 === c2 && c1 > best) best = c1;
      return;
    }
    const bit = 1 << (flowers.charCodeAt(i) - 97);
    go(i + 1, one, two, c1, c2);
    if (!(one & bit)) go(i + 1, one | bit, two, c1 + 1, c2);
    if (!(two & bit)) go(i + 1, one, two | bit, c1, c2 + 1);
  }
  go(0, 0, 0, 0, 0);
  return best;
}
