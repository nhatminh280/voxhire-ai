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

// keys = sorted (strip index * 2^21 + trace coordinate) of probes lying on ONE kind of trace only;
// every pair inside a strip that sits on different traces needs a detour
function countPairs(keys) {
  const SHIFT = 2097152; // 2^21 > 10^6
  let ans = 0;
  let j = 0;
  const len = keys.length;
  while (j < len) {
    const strip = Math.floor(keys[j] / SHIFT);
    let count = 0;
    let same = 0;
    let currBar = -1;
    while (j < len && Math.floor(keys[j] / SHIFT) === strip) {
      const bar = keys[j] - strip * SHIFT;
      count += 1;
      j += 1;
      if (bar === currBar) {
        same += 1;
      } else {
        ans -= (same * (same - 1)) / 2;
        currBar = bar;
        same = 1;
      }
    }
    ans -= (same * (same - 1)) / 2;
    ans += (count * (count - 1)) / 2;
  }
  return ans;
}

function solution(v_traces, h_traces, probes) {
  const SHIFT = 2097152;
  const k = probes.length;
  const verti = new Float64Array(k);
  const hori = new Float64Array(k);
  let nv = 0;
  let nh = 0;
  for (let p = 0; p < k; p++) {
    const x = probes[p][0];
    const y = probes[p][1];
    const idx1 = lowerBound(v_traces, x);
    const idx2 = lowerBound(h_traces, y);
    const onV = v_traces[idx1] === x;
    const onH = h_traces[idx2] === y;
    if (onV && onH) continue;
    if (onV) verti[nv++] = idx2 * SHIFT + x;
    else hori[nh++] = idx1 * SHIFT + y;
  }
  const a = verti.subarray(0, nv).sort();
  const b = hori.subarray(0, nh).sort();
  return countPairs(a) + countPairs(b);
}
