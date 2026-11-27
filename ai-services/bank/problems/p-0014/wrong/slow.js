// kind: slow
function solution(days, kinds) {
  // Correct but O(n^2): fills day 1, 2, ..., n in order without sorting. For every day it scans all episodes that
  // are still unplaced: the 'L' episode with the smallest reference day goes first (while any 'L' is left), then the
  // 'E' episode with the smallest reference day.
  const n = days.length;
  const used = new Array(n).fill(false);
  for (let day = 1; day <= n; day++) {
    let bestL = -1;
    let bestE = -1;
    for (let i = 0; i < n; i++) {
      if (used[i]) continue;
      if (kinds[i] === "L") {
        if (bestL === -1 || days[i] < days[bestL]) bestL = i;
      } else if (bestE === -1 || days[i] < days[bestE]) {
        bestE = i;
      }
    }
    if (bestL !== -1) {
      if (days[bestL] < day) return false; // this 'L' episode can never be placed any more
      used[bestL] = true;
    } else {
      if (days[bestE] > day) return false; // no unplaced episode may use this day
      used[bestE] = true;
    }
  }
  return true;
}
