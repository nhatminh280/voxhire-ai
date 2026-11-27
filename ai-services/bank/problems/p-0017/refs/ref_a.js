function solution(n, links, events) {
  // ar[u] = number of current links from tower u to a tower with a larger label;
  // ans = number of towers u with ar[u] === 0
  const ar = new Int32Array(n + 1);
  let ans = n;
  for (let i = 0; i < links.length; i++) {
    const u = Math.min(links[i][0], links[i][1]);
    if (ar[u] === 0) ans -= 1;
    ar[u] += 1;
  }
  const out = [];
  for (let i = 0; i < events.length; i++) {
    const ev = events[i];
    const kind = ev[0];
    if (kind === 1) {
      const u = Math.min(ev[1], ev[2]);
      if (ar[u] === 0) ans -= 1;
      ar[u] += 1;
    } else if (kind === 2) {
      const u = Math.min(ev[1], ev[2]);
      ar[u] -= 1;
      if (ar[u] === 0) ans += 1;
    } else {
      out.push(ans);
    }
  }
  return out;
}
