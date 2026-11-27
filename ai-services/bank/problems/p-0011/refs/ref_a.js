function solution(books) {
  // same algorithm as refs/ref_a.py (converted from solutions/correct/018.py)
  const L = [];
  for (const book of books) {
    let myMax = 0;
    for (let j = 0; j < book.length; j++) {
      const v = book[j] - j + 1;
      if (v > myMax) myMax = v;
    }
    L.push([myMax, book.length]);
  }
  L.sort((x, y) => (x[0] - y[0]) || (x[1] - y[1]));
  let answer = L[0][0];
  let curr = 0;
  for (let i = 0; i < L.length; i++) {
    const v = L[i][0] - curr;
    if (v > answer) answer = v;
    curr += L[i][1];
  }
  return answer;
}
