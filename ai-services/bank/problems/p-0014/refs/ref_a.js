function solution(days, kinds) {
  // blue = 'L' episodes (original 'B', may only move down), red = 'E' episodes (original 'R', may only move up)
  const blue = [];
  const red = [];
  for (let i = 0; i < days.length; i++) {
    if (kinds[i] === "L") blue.push(days[i]);
    else red.push(days[i]);
  }

  blue.sort((x, y) => x - y);
  red.sort((x, y) => x - y);

  let ok = true;
  let k = 1;
  for (const v of blue) {
    if (v < k) ok = false;
    k += 1;
  }
  for (const v of red) {
    if (v > k) ok = false;
    k += 1;
  }
  return ok;
}
