"""HTTP client of the code-runner + output checkers (SOW-03 §6, §7)."""
import httpx
from fastapi import HTTPException

from . import config


def check(checker: str, expected: str, actual: str) -> bool:
    if checker == "exact":
        return actual.rstrip("\n") == expected.rstrip("\n")
    a, e = actual.split(), expected.split()
    if checker.startswith("float"):
        eps = float(checker.split(":")[1]) if ":" in checker else 1e-6
        if len(a) != len(e):
            return False
        for x, y in zip(a, e):
            try:
                if abs(float(x) - float(y)) > eps * max(1.0, abs(float(y))):
                    return False
            except ValueError:
                if x != y:
                    return False
        return True
    return a == e


def run(language: str, code: str, tests: list[dict], limits: dict | None = None) -> dict:
    if not config.CODE_RUNNER_URL:
        raise HTTPException(503, "code_runner_not_configured")
    body = {"language": language, "code": code, "tests": [{"stdin": t["stdin"]} for t in tests],
            "limits": limits or {"time_ms": 2000, "memory_mb": 256}}
    try:
        r = httpx.post(f"{config.CODE_RUNNER_URL}/run", json=body, timeout=120)
    except httpx.HTTPError as e:
        raise HTTPException(503, f"code_runner_unreachable: {e}")
    if r.status_code == 429:
        raise HTTPException(429, "runner_busy")
    if r.status_code == 501:
        raise HTTPException(422, "language_unavailable")
    r.raise_for_status()
    return r.json()


def grade(problem: dict, language: str, code: str, only_visible: bool = False) -> dict:
    """Run tests, compare with the checker. Expected outputs never leave the backend for hidden tests."""
    tests = [t for t in problem["tests"] if not (only_visible and t.get("hidden"))]
    out = run(language, code, tests, problem.get("limits"))
    checker = problem.get("checker", "tokens")
    results, passed_w, total_w = [], 0.0, 0.0
    for t, res in zip(tests, out["results"]):
        w = float(t.get("weight", 1))
        ok = out["compile"]["ok"] and res.get("exit_code") == 0 and check(checker, t["stdout"], res.get("stdout", ""))
        total_w += w
        passed_w += w if ok else 0
        item = {"passed": ok, "hidden": bool(t.get("hidden")), "time_ms": res.get("time_ms"),
                "timed_out": res.get("timed_out"), "error": (res.get("stderr") or "")[:2000]}
        if not t.get("hidden"):
            item.update(stdin=t["stdin"], expected=t["stdout"], actual=(res.get("stdout") or "")[:4000])
        results.append(item)
    return {"compile": out["compile"], "results": results,
            "passed": sum(1 for r in results if r["passed"]), "total": len(results),
            "ratio": (passed_w / total_w) if total_w else 0.0}
