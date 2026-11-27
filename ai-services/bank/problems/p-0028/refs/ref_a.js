function solution(crates) {
  // the default sort compares UTF-16 code units: alphabetical for 'a'..'z'
  const ordered = crates.split("").sort();
  let picked = 0;
  for (let i = 0; i < crates.length; i++) {
    if (crates[i] !== ordered[i]) picked += 1;
  }
  return picked;
}
