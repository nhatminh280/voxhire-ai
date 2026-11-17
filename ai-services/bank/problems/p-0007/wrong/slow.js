// kind: slow
function solution(aisle, picks) {
  // correct but exponential: for every move, try every sequence of one-bin steps (left / right) of length 0, 1, 2, ...
  // (iterative deepening, no memo) until one ends on the target bin; about 2^d sequences for a move of d bins.
  // Leaving the aisle during the search never yields a shorter route on a straight line, so it stays correct.
  function reaches(pos, target, steps) {
    if (steps === 0) return pos === target;
    return reaches(pos - 1, target, steps - 1) || reaches(pos + 1, target, steps - 1);
  }
  let total = 0;
  for (let i = 1; i < picks.length; i++) {
    const start = aisle.indexOf(picks[i - 1]);
    const target = aisle.indexOf(picks[i]);
    let steps = 0;
    while (!reaches(start, target, steps)) steps++;
    total += steps;
  }
  return total;
}
