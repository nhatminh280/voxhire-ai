#!/usr/bin/env python3
"""Validate the question bank (data/bank/*.json).

Checks the schema of quiz.json, coding.json and screening.json, then compiles and
runs every coding reference solution and every starter on every test locally
(needs python3, node, javac/java and g++ on PATH):

- the reference must pass every test under the problem's checker;
- the starter must exit 0 on every input, and must NOT pass every test.

Usage: python3 scripts/bank/validate.py [--no-run]
Exit code 0 when everything passes, 1 otherwise. Python 3.9+, stdlib only.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

BANK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "data", "bank")
LANGS = ["python", "javascript", "java", "cpp"]
DIFFICULTIES = {"easy", "medium", "hard"}
COMPILE_TIMEOUT = 120

errors = []


def err(where, msg):
    errors.append("%s: %s" % (where, msg))


def load(name):
    with open(os.path.join(BANK, name), encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        err(name, 'top level must be {"items": [...]}')
        return []
    return data["items"]


def need(where, item, fields):
    ok = True
    for name, typ in fields:
        if name not in item:
            err(where, "missing field %r" % name)
            ok = False
        elif not isinstance(item[name], typ) or (typ is int and isinstance(item[name], bool)):
            err(where, "field %r has wrong type" % name)
            ok = False
    return ok


def check_unique_ids(name, items):
    seen = set()
    for it in items:
        if it.get("id") in seen:
            err(name, "duplicate id %s" % it.get("id"))
        seen.add(it.get("id"))


# ------------------------------------------------------------------ quiz
def check_quiz(items):
    check_unique_ids("quiz", items)
    for it in items:
        w = "quiz %s" % it.get("id")
        if not need(w, it, [("id", str), ("kind", str), ("title", str), ("question", str),
                            ("options", list), ("answer", int), ("explanation", str),
                            ("topic", str), ("difficulty", str), ("language", str),
                            ("tags", list), ("est_seconds", int)]):
            continue
        opts = it["options"]
        if it["kind"] != "quiz":
            err(w, "kind must be 'quiz'")
        if not 2 <= len(opts) <= 6:
            err(w, "needs 2-6 options")
        if not all(isinstance(o, str) and o.strip() for o in opts):
            err(w, "options must be non-empty strings")
        elif len({o.strip().lower() for o in opts}) != len(opts):
            err(w, "options are not distinct")
        if not 0 <= it["answer"] < len(opts):
            err(w, "answer index out of range")
        if any("all of the above" in o.lower() for o in opts if isinstance(o, str)):
            err(w, "'all of the above' is not allowed")
        if it["difficulty"] not in DIFFICULTIES:
            err(w, "bad difficulty")
        if it["language"] not in ("en", "vi"):
            err(w, "language must be en or vi")
        if not 45 <= it["est_seconds"] <= 120:
            err(w, "est_seconds must be 45-120")
        if not it["tags"]:
            err(w, "tags must not be empty")


# ------------------------------------------------------------------ screening
def check_screening(items):
    check_unique_ids("screening", items)
    for s in items:
        w = "screening %s" % s.get("id")
        if not need(w, s, [("id", str), ("name", str), ("language", str), ("questions", list)]):
            continue
        if s["language"] not in ("en", "vi"):
            err(w, "language must be en or vi")
        if not s["questions"]:
            err(w, "no questions")
        qids = set()
        for q in s["questions"]:
            qw = "%s/%s" % (w, q.get("id"))
            if not need(qw, q, [("id", str), ("text", str), ("tag", str), ("expected", str),
                                ("must_ask", bool), ("followup", str), ("est_minutes", int)]):
                continue
            if q["id"] in qids:
                err(qw, "duplicate question id")
            qids.add(q["id"])
            if q["tag"] not in ("qa", "behavioral"):
                err(qw, "tag must be qa or behavioral")
            if q["followup"] not in ("auto", "off"):
                err(qw, "followup must be auto or off")
            if not q["text"].strip() or not q["expected"].strip():
                err(qw, "text and expected must be non-empty")
            if q["est_minutes"] < 1:
                err(qw, "est_minutes must be >= 1")


# ------------------------------------------------------------------ coding: schema
def check_coding_schema(items):
    check_unique_ids("coding", items)
    good = []
    for it in items:
        w = "coding %s" % it.get("id")
        if not need(w, it, [("id", str), ("kind", str), ("title", str), ("statement", str),
                            ("difficulty", str), ("topic", str), ("tags", list),
                            ("est_minutes", int), ("languages", list), ("checker", str),
                            ("limits", dict), ("starter_code", dict),
                            ("reference_solution", dict), ("tests", list)]):
            continue
        ok = True
        if it["kind"] != "dsa":
            err(w, "kind must be 'dsa'")
        if it["difficulty"] not in DIFFICULTIES:
            err(w, "bad difficulty")
        for sec in ("**Input**", "**Output**", "**Example**", "**Constraints**"):
            if sec not in it["statement"]:
                err(w, "statement missing section %s" % sec)
        if sorted(it["languages"]) != sorted(LANGS):
            err(w, "languages must be %s" % LANGS)
        if parse_checker(it["checker"]) is None:
            err(w, "unknown checker %r" % it["checker"])
            ok = False
        for key in ("starter_code", "reference_solution"):
            for lang in LANGS:
                if not isinstance(it[key].get(lang), str) or not it[key][lang].strip():
                    err(w, "%s.%s missing" % (key, lang))
                    ok = False
        tests = it["tests"]
        for i, t in enumerate(tests):
            if not (isinstance(t, dict) and isinstance(t.get("stdin"), str)
                    and isinstance(t.get("stdout"), str) and isinstance(t.get("hidden"), bool)
                    and isinstance(t.get("weight"), int)):
                err(w, "test %d malformed" % i)
                ok = False
        if ok:
            hidden = sum(1 for t in tests if t["hidden"])
            if len(tests) < 6:
                err(w, "needs >= 6 tests")
            if hidden < 2:
                err(w, "needs >= 2 hidden tests")
            if len(tests) - hidden < 1:
                err(w, "needs >= 1 visible test")
            else:
                first = next(t for t in tests if not t["hidden"])
                if first["stdin"].strip() not in it["statement"] or first["stdout"].strip() not in it["statement"]:
                    err(w, "first visible test does not match the statement's Example")
        if ok:
            good.append(it)
    return good


# ------------------------------------------------------------------ coding: checker
def parse_checker(spec):
    if spec in ("tokens", "exact"):
        return spec
    if spec.startswith("float:"):
        try:
            return ("float", float(spec[6:]))
        except ValueError:
            return None
    return None


def outputs_match(checker, got, want):
    c = parse_checker(checker)
    if c == "exact":
        return got == want
    a, b = got.split(), want.split()
    if c == "tokens":
        return a == b
    eps = c[1]
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if x == y:
            continue
        try:
            fx, fy = float(x), float(y)
        except ValueError:
            return False
        if abs(fx - fy) > eps * max(1.0, abs(fy)):
            return False
    return True


# ------------------------------------------------------------------ coding: build + run
def build(lang, src, workdir):
    """Write and compile src; return (argv to run, compile error or None)."""
    os.makedirs(workdir, exist_ok=True)
    if lang == "python":
        path = os.path.join(workdir, "main.py")
        open(path, "w", encoding="utf-8").write(src)
        return [sys.executable, "-I", path], None
    if lang == "javascript":
        path = os.path.join(workdir, "main.js")
        open(path, "w", encoding="utf-8").write(src)
        return ["node", path], None
    if lang == "java":
        path = os.path.join(workdir, "Main.java")
        open(path, "w", encoding="utf-8").write(src)
        cmd = ["javac", "-encoding", "UTF-8", "-d", workdir, path]
        run = ["java", "-Xss64m", "-cp", workdir, "Main"]
    else:
        path = os.path.join(workdir, "main.cpp")
        exe = os.path.join(workdir, "main")
        open(path, "w", encoding="utf-8").write(src)
        cmd = ["g++", "-std=c++17", "-O2", "-o", exe, path]
        run = [exe]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=COMPILE_TIMEOUT)
    if p.returncode != 0:
        return None, (p.stderr or p.stdout).strip()[:800]
    return run, None


def run_tests(argv, tests, checker, timeout):
    """Return list of (exit_ok, passed, detail) per test."""
    results = []
    for t in tests:
        try:
            p = subprocess.run(argv, input=t["stdin"], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            results.append((False, False, "timeout"))
            continue
        if p.returncode != 0:
            results.append((False, False, "exit %d: %s" % (p.returncode, p.stderr.strip()[:300])))
            continue
        ok = outputs_match(checker, p.stdout, t["stdout"])
        results.append((True, ok, "" if ok else "got %r want %r" % (p.stdout[:200], t["stdout"][:200])))
    return results


def check_coding_runs(items, tmp):
    rows = []
    for it in items:
        w = "coding %s (%s)" % (it["id"], it["title"])
        # local slack over the judge limit: JVM start-up and cold caches
        timeout = max(10.0, 3 * it["limits"].get("time_ms", 2000) / 1000.0)
        cells = []
        for lang in LANGS:
            cell = []
            for which, key in (("ref", "reference_solution"), ("starter", "starter_code")):
                wd = os.path.join(tmp, it["id"], lang, which)
                argv, cerr = build(lang, it[key][lang], wd)
                if cerr:
                    err(w, "%s %s does not compile: %s" % (lang, which, cerr))
                    cell.append("%s:COMPILE-ERR" % which)
                    continue
                res = run_tests(argv, it["tests"], it["checker"], timeout)
                passed = sum(1 for r in res if r[1])
                if which == "ref":
                    for i, r in enumerate(res):
                        if not r[1]:
                            err(w, "%s reference fails test %d: %s" % (lang, i, r[2]))
                    cell.append("ref %d/%d" % (passed, len(res)))
                else:
                    for i, r in enumerate(res):
                        if not r[0]:
                            err(w, "%s starter crashes on test %d: %s" % (lang, i, r[2]))
                    if passed == len(res):
                        err(w, "%s starter passes every test (it should be empty)" % lang)
                    cell.append("starter %d/%d%s" % (passed, len(res),
                                                      "" if all(r[0] for r in res) else " CRASH"))
            cells.append("%s[%s]" % (lang, ", ".join(cell)))
        rows.append((it["title"], cells))
    return rows


def main():
    run = "--no-run" not in sys.argv[1:]
    quiz = load("quiz.json")
    coding = load("coding.json")
    screening = load("screening.json")
    check_quiz(quiz)
    check_screening(screening)
    good = check_coding_schema(coding)
    print("quiz.json:      %d items" % len(quiz))
    print("screening.json: %d sets, %d questions" % (len(screening), sum(len(s.get("questions", [])) for s in screening)))
    print("coding.json:    %d problems, %d tests" % (len(coding), sum(len(c.get("tests", [])) for c in coding)))
    if run:
        missing = [t for t in ("node", "javac", "java", "g++") if not shutil.which(t)]
        if missing:
            err("toolchain", "not on PATH: %s" % ", ".join(missing))
        else:
            tmp = tempfile.mkdtemp(prefix="bank-validate-")
            try:
                rows = check_coding_runs(good, tmp)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            print("\nper-problem results (tests passed):")
            for title, cells in rows:
                print("- %s" % title)
                for c in cells:
                    print("    %s" % c)
    if errors:
        print("\nFAILED: %d problem(s)" % len(errors))
        for e in errors:
            print("  - " + e)
        sys.exit(1)
    print("\nOK: all checks passed")


if __name__ == "__main__":
    main()
