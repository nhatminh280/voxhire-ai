// kind: slow
function solution(n, links, events) {
  // correct but O(q * (n + m)): keep the full adjacency and, at every drill, rescan every tower
  // and every link to count the towers none of whose current neighbours has a larger label
  const adj = [];
  for (let i = 0; i <= n; i++) adj.push(new Set());
  for (const [a, b] of links) {
    adj[a].add(b);
    adj[b].add(a);
  }
  const out = [];
  for (const ev of events) {
    if (ev[0] === 1) {
      adj[ev[1]].add(ev[2]);
      adj[ev[2]].add(ev[1]);
    } else if (ev[0] === 2) {
      adj[ev[1]].delete(ev[2]);
      adj[ev[2]].delete(ev[1]);
    } else {
      let alive = 0;
      for (let u = 1; u <= n; u++) {
        let higher = 0;
        for (const v of adj[u]) if (v > u) higher++;
        if (higher === 0) alive++;
      }
      out.push(alive);
    }
  }
  return out;
}
