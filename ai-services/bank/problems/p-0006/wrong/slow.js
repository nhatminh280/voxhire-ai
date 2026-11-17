// kind: slow
function solution(runs) {
  // Correct but O(n * sum(runs)): every single push is tried as the start of a window (instead of handling a whole
  // run at once), then the runs after it are walked until the height sinks below the start. Fine for small runs,
  // hopeless when runs reach 10^9. (An O(n^3) version is still fast in JavaScript at n = 1000.)
  const n = runs.length;
  let total = 0;
  for (let i = 0; i < n; i += 2) {
    for (let x = 1; x <= runs[i]; x++) {
      // the window starts with the last x pushes of run i
      let height = x;
      for (let j = i + 1; j < n; j++) {
        if (j % 2 === 0) {
          height += runs[j];
        } else {
          if (runs[j] >= height) {
            total += 1; // the height comes back to the start inside this pop run
          }
          height -= runs[j];
          if (height < 0) break;
        }
      }
    }
  }
  return total;
}
