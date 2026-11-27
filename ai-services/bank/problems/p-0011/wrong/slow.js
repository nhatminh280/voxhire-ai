// kind: slow
function solution(books) {
  // correct but O(n^2): picks the book with the smallest entry requirement by a linear scan each time (no sort)
  const n = books.length;
  const reqs = new Array(n);
  for (let i = 0; i < n; i++) {
    let r = 0;
    for (let j = 0; j < books[i].length; j++) r = Math.max(r, books[i][j] - j + 1);
    reqs[i] = r;
  }
  const used = new Array(n).fill(false);
  let answer = 0;
  let done = 0;
  for (let step = 0; step < n; step++) {
    let best = -1;
    for (let i = 0; i < n; i++) {
      if (!used[i] && (best < 0 || reqs[i] < reqs[best])) best = i;
    }
    used[best] = true;
    answer = Math.max(answer, reqs[best] - done);
    done += books[best].length;
  }
  return answer;
}
