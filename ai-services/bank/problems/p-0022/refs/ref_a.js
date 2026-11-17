function solution(loads) {
  // walk from the end of the train towards the locomotive, keeping the largest load seen so far;
  // every strictly larger load is one more pass that changes the train
  const n = loads.length;
  let best = loads[n - 1];
  let ans = 0;
  for (let i = n - 2; i >= 0; i--) {
    if (loads[i] > best) {
      ans += 1;
      best = loads[i];
    }
  }
  return ans;
}
