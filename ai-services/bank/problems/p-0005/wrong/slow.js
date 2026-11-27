// kind: slow
// Correct but O(n^2 * m): for every launch shelf and every turning shelf, simulate that flight (a generator yields the
// letters of shelves start..turn, then turn-1 down to 0), build the log letter by letter up to the length of `scans`,
// and compare it with `scans`.
function* flight(shelves, start, turn) {
  for (let p = start; p <= turn; p++) yield shelves[p];
  for (let p = turn - 1; p >= 0; p--) yield shelves[p];
}

function solution(shelves, scans) {
  const n = shelves.length;
  const m = scans.length;
  for (let start = 0; start < n; start++) {
    for (let turn = start; turn < n; turn++) {
      let log = "";
      for (const letter of flight(shelves, start, turn)) {
        if (log.length === m) break;
        log += letter;
      }
      if (log === scans) return true;
    }
  }
  return false;
}
