// same algorithm as refs/ref_a.py (converted from solutions/correct/032.py)
function solution(runs) {
  // runs[0], runs[2], ... are runs of pushes; runs[1], runs[3], ... are runs of pops.
  // openLeft: pushes not yet popped, counted from the last point where the stack went below every earlier level.
  // levels / extras: stack of the levels where a pop run ended (strictly increasing upwards) and, for each,
  // the number of earlier visits of that level that can still start a window ending at this level.
  // All values stay below 2^53: openLeft <= sum(runs) <= 10^12, count <= ~1.3 * 10^14.
  let count = 0;
  let openLeft = 0;
  let levels = [];
  let extras = [];
  for (let i = 0; i < runs.length; i++) {
    const c = runs[i];
    if (i % 2 === 1) {
      count += Math.min(c, openLeft);
      openLeft -= c;
      while (levels.length > 0 && levels[levels.length - 1] > openLeft) {
        levels.pop();
        count += extras.pop();
      }
      if (levels.length > 0 && levels[levels.length - 1] === openLeft) {
        count += extras[extras.length - 1];
        extras[extras.length - 1] += 1;
      } else {
        levels.push(openLeft);
        extras.push(1);
      }
      if (openLeft < 0) {
        openLeft = 0;
        levels = [];
        extras = [];
      }
    } else {
      openLeft += c;
    }
  }
  return count;
}
