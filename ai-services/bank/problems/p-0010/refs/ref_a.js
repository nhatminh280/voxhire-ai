function solution(left, right) {
  const n = left.length;
  let k = 1;
  for (let i = 0; i < n; i++) {
    if (left[i] === "1" && right[i] === "1") {
      k = 0;
      break;
    }
  }
  return k === 1;
}
