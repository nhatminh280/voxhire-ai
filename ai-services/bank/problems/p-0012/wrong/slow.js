// kind: slow
function solution(stamps) {
  // Correct but O(n^2): same greedy as the reference, the strictly smaller / strictly larger earlier clips are counted
  // by scanning the whole prefix for every clip.
  let res = 0;
  for (let i = 0; i < stamps.length; i++) {
    const x = stamps[i];
    let smaller = 0;
    let larger = 0;
    for (let j = 0; j < i; j++) {
      const y = stamps[j];
      if (y < x) smaller++;
      else if (y > x) larger++;
    }
    res += Math.min(smaller, larger);
  }
  return res;
}
