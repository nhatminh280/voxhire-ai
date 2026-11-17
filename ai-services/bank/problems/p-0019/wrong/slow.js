// kind: slow
function solution(clips, segments) {
  // Correct but O(n^2): the rank of every clip is found by counting, over the whole list, the clips with a smaller
  // timestamp (no sorting, no hash map). A new piece starts wherever the rank does not go up by exactly one.
  const n = clips.length;
  const rank = new Array(n).fill(0);
  for (let i = 0; i < n; i++) {
    const x = clips[i];
    let r = 0;
    for (let j = 0; j < n; j++) {
      if (clips[j] < x) r += 1;
    }
    rank[i] = r;
  }
  let pieces = 1;
  for (let i = 1; i < n; i++) {
    if (rank[i] !== rank[i - 1] + 1) pieces += 1;
  }
  return pieces <= segments;
}
