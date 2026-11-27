function solution(n, broken_claims, healthy_claims) {
  // same algorithm as refs/ref_a.py (converted from solutions/correct/013.py): every claim is an undirected edge of
  // weight w (1 = broken claim, 0 = healthy claim); an iterative BFS labels val[v] = val[u] ^ w, counts both sides of
  // each component and returns -1 on the first conflicting edge. Adjacency lists are stored as linked arrays.
  const m = broken_claims.length + healthy_claims.length;
  const head = new Int32Array(n + 1).fill(-1);
  const next = new Int32Array(2 * m);
  const to = new Int32Array(2 * m);
  const weight = new Uint8Array(2 * m);
  let e = 0;
  function add(u, v, w) {
    to[e] = v;
    weight[e] = w;
    next[e] = head[u];
    head[u] = e;
    e++;
  }
  for (const [u, v] of healthy_claims) {
    add(u, v, 0);
    add(v, u, 0);
  }
  for (const [u, v] of broken_claims) {
    add(u, v, 1);
    add(v, u, 1);
  }
  const val = new Int8Array(n + 1).fill(-1);
  const q = new Int32Array(n);
  let r = 0;
  for (let i = 1; i <= n; i++) {
    if (val[i] !== -1) continue;
    let qh = 0;
    let qt = 0;
    q[qt++] = i;
    val[i] = 0;
    const c = [1, 0];
    while (qh < qt) {
      const u = q[qh++];
      for (let k = head[u]; k !== -1; k = next[k]) {
        const v = to[k];
        const x = val[u] ^ weight[k];
        if (val[v] === -1) {
          val[v] = x;
          c[x]++;
          q[qt++] = v;
        } else if (val[v] !== x) {
          return -1;
        }
      }
    }
    r += Math.max(c[0], c[1]);
  }
  return r;
}
