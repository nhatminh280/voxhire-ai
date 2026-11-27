// kind: slow
// Correct but O(k^2): classify every probe once, then test every pair of probes.
function lowerBound(arr, v) {
  let lo = 0;
  let hi = arr.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (arr[mid] < v) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function solution(v_traces, h_traces, probes) {
  const k = probes.length;
  const kind = new Int32Array(k); // 1 = vertical trace only, 2 = horizontal trace only, 0 = crossing
  const strip = new Int32Array(k);
  const trace = new Int32Array(k);
  for (let p = 0; p < k; p++) {
    const x = probes[p][0];
    const y = probes[p][1];
    const i = lowerBound(v_traces, x);
    const j = lowerBound(h_traces, y);
    const onV = v_traces[i] === x;
    const onH = h_traces[j] === y;
    if (onV && onH) kind[p] = 0;
    else if (onV) {
      kind[p] = 1;
      strip[p] = j;
      trace[p] = x;
    } else {
      kind[p] = 2;
      strip[p] = i;
      trace[p] = y;
    }
  }
  let ans = 0;
  for (let a = 0; a < k; a++) {
    const ka = kind[a];
    if (ka === 0) continue;
    const sa = strip[a];
    const ta = trace[a];
    for (let b = a + 1; b < k; b++) {
      if (kind[b] === ka && strip[b] === sa && trace[b] !== ta) ans += 1;
    }
  }
  return ans;
}
