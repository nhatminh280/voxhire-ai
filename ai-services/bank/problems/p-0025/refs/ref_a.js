function shortestRound(s) {
  // a / b: sure points of Red (odd questions) / Blue (even questions); ca / cb: their '?' questions so far;
  // ra / rb: questions each team still has to answer after the current one
  let a = 0;
  let b = 0;
  let ra = 5;
  let rb = 5;
  let ca = 0;
  let cb = 0;
  let ans = 10;
  for (let i = 0; i < 10; i++) {
    if (i % 2 === 0) {
      ra -= 1;
      if (s[i] === "1") a += 1;
      else if (s[i] === "?") ca += 1;
    } else {
      rb -= 1;
      if (s[i] === "1") b += 1;
      else if (s[i] === "?") cb += 1;
    }
    if (cb + b - a > ra || ca + a - b > rb) {
      ans = i + 1;
      break;
    }
  }
  return ans;
}

function solution(forecasts) {
  const out = new Array(forecasts.length);
  for (let k = 0; k < forecasts.length; k++) out[k] = shortestRound(forecasts[k]);
  return out;
}
