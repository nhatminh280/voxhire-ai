// kind: slow
function solution(rooms, slots) {
  // correct, but finds how many sessions share the room / the slot of each session with a full scan: O(n^2)
  const n = rooms.length;
  let bad = 0;
  for (let i = 0; i < n; i++) {
    let sameRoom = 0;
    let sameSlot = 0;
    for (let j = 0; j < n; j++) {
      if (rooms[j] === rooms[i]) sameRoom++;
      if (slots[j] === slots[i]) sameSlot++;
    }
    bad += (sameRoom - 1) * (sameSlot - 1);
  }
  const total = ((n * (n - 1)) / 2) * (n - 2) / 3;
  return total - bad;
}
