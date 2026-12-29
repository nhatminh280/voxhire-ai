"""OA code review (#78): after the OA report is written, a background job asks the AI bridge to review each task's code
and stores the review next to the task in the report. The runner's score stays the number of record: no score, verdict
hint, item or competency changes, and a failed or slow review leaves the report as it was.

sqlite + a fake httpx.post (the shared env fixture of test_server_proctor); no network, no secrets."""
import copy

import httpx
import pytest

from backend.app import evaluator, services as sv
from backend.app.entities import PhaseSession
from test_server_proctor import Reply, env  # noqa: F401 — the shared sqlite fixture

REAL_START = sv.start_code_review  # the conftest fixture records starts instead; the one-job tests use the real one

CODE = "n = int(input())\nprint(n * (n - 1) // 2)\n"
SNAPSHOT = {"quiz": [{"ref": "q1", "topic": "python", "answer": 1}],
            "coding": [{"ref": "c1", "title": "Sum", "statement": "Print 1 + ... + n.", "tests": [{"in": "1"}],
                        "starter_code": {"python": "# write here\n"}},
                       {"ref": "c2", "title": "Reverse", "statement": "Reverse s.", "tests": [{"in": "a"}],
                        "starter_code": {"python": "# write here\n"}}],
            "languages": ["python"], "weights": {"quiz": 40, "coding": 60}}
REVIEW = {"task_id": "c1", "approach": "Closed form.", "quality": "Tidy.", "failure_cause": "n - 1 should be n + 1.",
          "snippets": [{"code": "print(n * (n - 1) // 2)", "note": "off by one"}]}


def _result(c2_code="# write here\n", **c1):
    coding = [{"task_id": "c1", "title": "Sum", "language": "python", "runs": 2, "code": CODE, "passed": 1, "total": 4,
               "ratio": 0.25, "compiled": True, "compile_error": None, **c1},
              {"task_id": "c2", "title": "Reverse", "language": "python", "runs": 0, "code": c2_code, "passed": 0,
               "total": 1, "ratio": 0.0, "compiled": True}]
    return {"score": 55, "quiz_pct": 100, "coding_pct": 25, "quiz": [{"ref": "q1", "topic": "python", "correct": True,
                                                                     "answered": True}],
            "coding": coding, "incomplete": False}


def _graded_oa(env, ai_assist=True, **result):
    """A submitted OA whose report the evaluator wrote (our own score), ready for the code review."""
    sid, _ = env.make(report=False, ai_assist=ai_assist)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.oa_state = {"snapshot": SNAPSHOT, "result": _result(**result), "submitted_at": sv.now().isoformat()}
        ctx = {"type": "oa", "mode": s.mode, "language": "en", "oa": s.oa_state["result"], "events": []}
        s.report = evaluator.evaluate(ctx) if ai_assist else evaluator.manual(ctx)
        s.status = "done"
    return sid


def _review_reply(env, *reviews):
    env.bridge.reply = Reply(200, {"prompt_version": "v1", "reviews": list(reviews or [REVIEW])})


def _review_calls(env):
    return [c for c in env.bridge.calls if c["url"].endswith("/code-review")]


def test_the_review_is_stored_next_to_its_task_and_no_score_moves(env):
    sid = _graded_oa(env)
    before = copy.deepcopy(env.session(sid).report)
    _review_reply(env)
    sv.run_code_review(sid)
    calls = _review_calls(env)
    assert len(calls) == 1 and calls[0]["timeout"] == evaluator.CODE_REVIEW_BRIDGE_TIMEOUT
    sent = calls[0]["json"]
    assert [p["task_id"] for p in sent["problems"]] == ["c1"]  # c2 is the untouched starter: not reviewed
    assert sent["problems"][0]["statement"] == "Print 1 + ... + n." and sent["problems"][0]["code"] == CODE
    assert sent["session_id"] == sid and "events" not in sent
    after = env.session(sid).report
    assert after["oa"]["coding"][0]["ai_review"] == {k: v for k, v in REVIEW.items() if k != "task_id"}
    assert "ai_review" not in after["oa"]["coding"][1]
    oa = {k: v for k, v in after["oa"].items() if k != "code_review_of"}
    oa["coding"] = [{k: v for k, v in c.items() if k != "ai_review"} for c in oa["coding"]]
    assert {**after, "oa": oa} == before  # score, verdict hint, items, competencies, summary: all as they were
    assert ("code_review_ready", {"case_id": env.session(sid).case_id, "session_id": sid}) in env.published
    assert not any(kind == "report_ready" for kind, _ in env.published)  # HR is not told "report ready" twice


def test_score_like_keys_in_the_reply_are_never_stored(env):
    sid = _graded_oa(env)
    _review_reply(env, {**REVIEW, "score": 100, "verdict_hint": "pass", "snippets": [
        {"code": "print(1)", "note": "n", "score": 5}, {"code": "  ", "note": "blank"}, "junk"]})
    sv.run_code_review(sid)
    review = env.session(sid).report["oa"]["coding"][0]["ai_review"]
    assert set(review) == {"approach", "quality", "failure_cause", "snippets"}
    assert review["snippets"] == [{"code": "print(1)", "note": "n"}]
    assert env.session(sid).report["score"] == 55


@pytest.mark.parametrize("reply", [Reply(204), Reply(503, {"detail": "code_review_unavailable"}),
                                   Reply(200, {"reviews": "nope"}), Reply(200, {"reviews": []}),
                                   httpx.ReadTimeout("slow")])
def test_no_review_leaves_the_report_as_it_was(env, reply):
    sid = _graded_oa(env)
    before = copy.deepcopy(env.session(sid).report)
    env.bridge.reply = reply
    sv.run_code_review(sid)
    assert len(_review_calls(env)) == 1
    assert env.session(sid).report == before
    assert env.published == []


def test_ai_assist_off_is_never_reviewed(env):
    sid = _graded_oa(env, ai_assist=False)
    _review_reply(env)
    sv.run_code_review(sid)
    assert _review_calls(env) == []


def test_only_starter_or_blank_code_is_no_call(env):
    sid = _graded_oa(env, code="# write here\n")
    _review_reply(env)
    sv.run_code_review(sid)
    assert _review_calls(env) == []


def test_a_pending_runner_result_is_not_reviewed_yet(env):
    sid = _graded_oa(env)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.oa_state = {**s.oa_state, "result": {**s.oa_state["result"], "incomplete": True}}
    _review_reply(env)
    sv.run_code_review(sid)
    assert _review_calls(env) == []


def test_the_fallback_report_has_no_oa_part_and_is_not_reviewed(env):
    sid = _graded_oa(env)
    with env.db_session() as d:
        d.get(PhaseSession, sid).report = {"version": 2, "source": "fallback", "score": 55, "items": []}
    _review_reply(env)
    sv.run_code_review(sid)
    assert _review_calls(env) == []


def test_code_changed_meanwhile_is_not_written(env, monkeypatch):
    sid = _graded_oa(env)
    real = evaluator.code_reviews

    def regraded_during_the_call(req):
        with env.db_session() as d:  # oa_regrade / a re-evaluate moved the result while the bridge answered
            s = d.get(PhaseSession, sid)
            s.oa_state = {**s.oa_state, "result": _result(code=CODE + "# more\n")}
        return real(req)

    monkeypatch.setattr(sv.evaluator, "code_reviews", regraded_during_the_call)
    _review_reply(env)
    sv.run_code_review(sid)
    assert "ai_review" not in env.session(sid).report["oa"]["coding"][0]


def test_a_failure_inside_the_job_is_logged_by_type_only(env, monkeypatch, caplog):
    sid = _graded_oa(env)

    def boom(req):
        raise RuntimeError(CODE)

    monkeypatch.setattr(sv.evaluator, "code_reviews", boom)
    with caplog.at_level("WARNING"):
        sv.run_code_review(sid)
    assert "RuntimeError" in caplog.text and "print(n" not in caplog.text


def test_with_code_reviews_touches_only_the_coding_rows():
    rep = {"score": 40, "verdict_hint": "fail", "items": [{"label": "Task · Sum", "score": 3}],
           "oa": {"quiz": {"correct": 1, "total": 1}, "coding": [{"task_id": "c1"}, {"task_id": "c2"}]}}
    out = evaluator.with_code_reviews(rep, {"c2": {"approach": "a"}, "c9": {"approach": "x"}})
    assert out["oa"]["coding"] == [{"task_id": "c1"}, {"task_id": "c2", "ai_review": {"approach": "a"}}]
    assert {k: v for k, v in out.items() if k != "oa"} == {k: v for k, v in rep.items() if k != "oa"}
    assert rep["oa"]["coding"][1] == {"task_id": "c2"}  # the input is not changed
    assert evaluator.with_code_reviews({"score": 1}, {"c1": {}}) == {"score": 1}


def _regrade(env, monkeypatch, sid, report=None, **result):
    """HR's re-evaluate (or a rerun / the sweeper): the post-session job writes a fresh report over the old one."""
    monkeypatch.setattr(sv, "start_server_proctor", lambda sid: None)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        s.status = "evaluating"
        if result:
            s.oa_state = {**s.oa_state, "result": _result(**result)}
        if report is not None:
            s.report = report
    sv.run_post_session(sid)


def _reviewed(env):
    sid = _graded_oa(env)
    _review_reply(env)
    sv.run_code_review(sid)
    env.bridge.calls.clear()
    return sid


def test_post_session_starts_the_review_after_writing_an_ai_oa_report(env, monkeypatch, code_review_jobs):
    sid = _graded_oa(env)
    _regrade(env, monkeypatch, sid, report={})  # a report with no oa part: nothing to keep
    assert env.session(sid).report["score"] == 55 and code_review_jobs == [sid]


def test_post_session_without_ai_assist_starts_no_review(env, monkeypatch, code_review_jobs):
    sid = _graded_oa(env, ai_assist=False)
    _regrade(env, monkeypatch, sid)
    assert env.session(sid).report is not None and code_review_jobs == []


def test_a_reevaluate_on_the_same_code_keeps_the_review_and_starts_no_job(env, monkeypatch, code_review_jobs):
    sid = _reviewed(env)
    _regrade(env, monkeypatch, sid)
    report = env.session(sid).report
    assert report["oa"]["coding"][0]["ai_review"]["approach"] == "Closed form."  # never gone, not even for a moment
    assert code_review_jobs == [] and _review_calls(env) == []


def test_new_code_drops_the_old_review_and_starts_a_job(env, monkeypatch, code_review_jobs):
    sid = _reviewed(env)
    _regrade(env, monkeypatch, sid, code=CODE + "# fixed\n")
    assert "ai_review" not in env.session(sid).report["oa"]["coding"][0] and code_review_jobs == [sid]


def test_same_code_without_a_review_asks_again_and_a_pass_never_pays_twice(env, monkeypatch, code_review_jobs):
    sid = _graded_oa(env)  # its review failed (or has not written yet)
    _regrade(env, monkeypatch, sid)
    assert code_review_jobs == [sid]  # start_code_review keeps it to one job: a running one only makes one more pass
    sid2 = _reviewed(env)
    sv.run_code_review(sid2)  # the report already holds a review of this very code: no bridge call
    assert _review_calls(env) == []


def test_the_review_records_which_code_it_covers(env):
    sid = _reviewed(env)
    with env.db_session() as d:
        s = d.get(PhaseSession, sid)
        assert s.report["oa"]["code_review_of"] == sv.code_review_key(sv.code_review_request(s))


def test_one_job_per_session_and_a_start_while_it_runs_makes_one_more_pass(env, monkeypatch):
    monkeypatch.setattr(sv, "start_code_review", REAL_START)
    monkeypatch.setattr(sv, "_CR_ACTIVE", set())
    monkeypatch.setattr(sv, "_CR_AGAIN", set())
    threads, passes = [], []

    class FakeThread:
        def __init__(self, target=None, args=(), daemon=None):
            threads.append((target, args))

        def start(self):
            pass

    monkeypatch.setattr(sv.threading, "Thread", FakeThread)

    def one_pass(sid_):
        passes.append(sid_)
        if len(passes) == 1:
            sv.start_code_review(sid_)  # asked again while it runs
            sv.start_code_review(sid_)
    monkeypatch.setattr(sv, "_code_review_pass", one_pass)
    sv.start_code_review("s1")
    sv.start_code_review("s1")
    assert threads == [(sv.run_code_review, ("s1",))]  # one thread, the second call only marks "again"
    sv.run_code_review("s1")
    assert passes == ["s1", "s1"] and sv._CR_ACTIVE == set() and sv._CR_AGAIN == set()
    sv.start_code_review("s1")
    assert len(threads) == 2  # done: a new start runs a new job


def test_at_most_two_reviews_call_the_bridge_at_once(env, monkeypatch):
    sid = _graded_oa(env)
    held = []

    def bridge(req):
        held.append(sv._CR_SLOTS._value)
        return None
    monkeypatch.setattr(sv.evaluator, "code_reviews", bridge)
    sv.run_code_review(sid)
    assert sv.CODE_REVIEW_SLOTS == 2 and held == [1]  # the call holds one of the two slots
    assert sv._CR_SLOTS._value == 2  # and gives it back


def test_code_reviews_in_reads_back_what_with_code_reviews_wrote():
    rep = {"oa": {"coding": [{"task_id": "c1"}, {"task_id": "c2"}]}}
    reviews = {"c2": {"approach": "a", "quality": "", "failure_cause": "", "snippets": []}}
    assert evaluator.code_reviews_in(evaluator.with_code_reviews(rep, reviews)) == reviews
    assert evaluator.code_reviews_in(None) == {} and evaluator.code_reviews_in({"oa": {"coding": "x"}}) == {}
