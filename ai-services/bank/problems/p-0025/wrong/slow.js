// kind: slow
// Correct but very slow: tries every way the '?' questions can turn out, and after each question decides whether the
// host stops by trying every way ALL the remaining questions could still go (the host ignores the forecast):
// the round is over when every continuation ends with the same team strictly ahead.
function isDecided(outcome, upto) {
  const rest = 9 - upto; // questions upto+1 .. 9 (0-based) are still to be asked
  let red0 = 0;
  let blue0 = 0;
  for (let i = 0; i <= upto; i++) {
    if (i % 2 === 0) red0 += outcome[i];
    else blue0 += outcome[i];
  }
  let redAlways = true;
  let blueAlways = true;
  for (let mask = 0; mask < (1 << rest); mask++) {
    let red = red0;
    let blue = blue0;
    for (let k = 0; k < rest; k++) {
      const pos = upto + 1 + k;
      const bit = (mask >> k) & 1;
      if (pos % 2 === 0) red += bit;
      else blue += bit;
    }
    if (!(red > blue)) redAlways = false;
    if (!(blue > red)) blueAlways = false;
  }
  return redAlways || blueAlways;
}

function roundLength(outcome) {
  for (let i = 0; i < 10; i++) {
    if (isDecided(outcome, i)) return i + 1;
  }
  return 10;
}

function solution(forecasts) {
  const out = [];
  for (const s of forecasts) {
    const unknown = [];
    const base = [];
    for (let i = 0; i < 10; i++) {
      if (s[i] === "?") unknown.push(i);
      base.push(s[i] === "1" ? 1 : 0);
    }
    let best = 10;
    for (let mask = 0; mask < (1 << unknown.length); mask++) {
      const outcome = base.slice();
      for (let k = 0; k < unknown.length; k++) outcome[unknown[k]] = (mask >> k) & 1;
      best = Math.min(best, roundLength(outcome));
    }
    out.push(best);
  }
  return out;
}
