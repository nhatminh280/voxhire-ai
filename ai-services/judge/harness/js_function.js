"use strict";
// Harness chế độ function (JavaScript). `node --max-old-space-size=N js_function.js <workdir>` trong jail.
// stdin: {"inputs": [...]}. Nạp <workdir>/solution.js (code + module.exports = {f: <hàm>}), gọi f, ghi {"value": ...} vào fd 3.
// Thoát: 0 = đã ghi kết quả; 4 = lỗi nạp; 5 = lỗi lúc chạy hoặc giá trị không đổi được sang JSON.
const fs = require("fs");
const path = require("path");

const EXIT_LOAD = 4;
const EXIT_RUNTIME = 5;

function fail(code, msg) {
  try { fs.writeSync(2, String(msg).slice(0, 2000).replace(/\n+$/, "") + "\n"); } catch (_) {}
  process.exit(code);
}

// Chỉ nhận số hữu hạn, chuỗi, bool, null, mảng, object thường (đệ quy). Mọi thứ khác (undefined, NaN, Set, BigInt, hàm...) là lỗi.
function check(v, depth) {
  if (depth > 10000) throw new TypeError("too deep");
  if (v === null || typeof v === "string" || typeof v === "boolean") return;
  if (typeof v === "number") { if (!Number.isFinite(v)) throw new TypeError("non-finite number"); return; }
  if (Array.isArray(v)) { for (let i = 0; i < v.length; i++) { if (!(i in v)) throw new TypeError("hole in array"); check(v[i], depth + 1); } return; }
  if (typeof v === "object" && Object.getPrototypeOf(v) === Object.prototype) { for (const k of Object.keys(v)) check(v[k], depth + 1); return; }
  throw new TypeError("unsupported type " + typeof v);
}

function writeAll(fd, buf) {
  let off = 0;
  while (off < buf.length) {
    try { off += fs.writeSync(fd, buf, off, buf.length - off); }
    catch (e) { if (e.code !== "EAGAIN") throw e; }
  }
}

function finish(value) {
  let data;
  try {
    check(value, 0);
    data = Buffer.from(JSON.stringify({ value }), "utf8");
  } catch (e) {
    fail(EXIT_RUNTIME, "giá trị trả về không đổi được sang JSON (" + e.message + ")");
  }
  try { writeAll(3, data); } catch (e) { fail(EXIT_RUNTIME, "cannot write result: " + e.message); }
  process.exit(0);
}

let inputs, f;
try {
  const dir = process.argv[2];
  inputs = JSON.parse(fs.readFileSync(0, "utf8")).inputs;
  if (!Array.isArray(inputs)) throw new TypeError("inputs must be an array");
  f = null;
  try {
    f = require(path.join(dir, "solution.js")).f;
  } catch (e) {
    fail(EXIT_LOAD, (e && e.name ? e.name + ": " : "") + (e && e.message ? e.message : e));
  }
  if (typeof f !== "function") fail(EXIT_LOAD, "function not found");
} catch (e) {
  fail(EXIT_RUNTIME, "bad harness input: " + (e && e.message));
}

try {
  const r = f(...inputs);
  if (r !== null && typeof r === "object" && typeof r.then === "function") {
    r.then(finish, (e) => fail(EXIT_RUNTIME, (e && e.stack) || String(e)));
  } else {
    finish(r);
  }
} catch (e) {
  fail(EXIT_RUNTIME, (e && e.stack) || String(e));
}
