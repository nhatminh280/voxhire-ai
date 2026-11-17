function solution(rooms, slots) {
  // same algorithm as ref_a.py: all triples minus, for every session, (others in its room) x (others in its slot)
  const n = rooms.length;
  const c1 = new Map();
  const c2 = new Map();
  for (let i = 0; i < n; i++) {
    c1.set(rooms[i], (c1.get(rooms[i]) || 0) + 1);
    c2.set(slots[i], (c2.get(slots[i]) || 0) + 1);
  }
  let bad = 0;
  for (let i = 0; i < n; i++) {
    bad += (c1.get(rooms[i]) - 1) * (c2.get(slots[i]) - 1);
  }
  // n*(n-1)/2 is an integer, times (n-2) is divisible by 3; every step stays below 2^53 for n <= 2*10^5
  const total = ((n * (n - 1)) / 2) * (n - 2) / 3;
  return total - bad;
}
