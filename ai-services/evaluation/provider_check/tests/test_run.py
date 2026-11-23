import json
import threading
from types import SimpleNamespace

from app.llm.errors import LlmBudgetExceeded, LlmTimeout
from evaluation.followup_replay.tests.helpers import default_turns, log_line, make_context
from evaluation.provider_check import picks, run as R


class FakeClient:
    """One arm's client: records its calls in ``log`` (shared, to see the interleaving)."""

    def __init__(self, arm, log, provider, fail=None, guard_ok=True, budget_after=None, question=None):
        self.arm, self.log, self.provider, self.fail = arm, log, provider, fail
        self.question = question or "Bạn dựa vào đâu để chọn Zorbex?"
        self.guard_ok, self.budget_after, self.n = guard_ok, budget_after, 0
        self.lock = threading.Lock()

    def call_with_record(self, agent, messages, result_type, *, interview_id=None):
        with self.lock:
            self.log.append((self.arm, agent, messages, interview_id))
            self.n += 1
            n = self.n
        if self.budget_after is not None and n > self.budget_after:
            raise LlmBudgetExceeded("cap")
        rec = SimpleNamespace(call_id=f"{self.arm}{n}", provider=self.provider, ttft_s=0.4, total_s=0.9, cost_usd=0.001)
        if agent == "guard":
            return result_type(ok=self.guard_ok, types=[] if self.guard_ok else ["F3"], reason="r"), rec
        if self.fail:
            err = LlmTimeout("slow")
            err.record = SimpleNamespace(call_id=f"{self.arm}{n}", provider=self.provider, ttft_s=None, total_s=4.0,
                                         cost_usd=0.0)
            raise err
        return result_type(move="dig", question=self.question), rec


def _points(tmp_path, n=2):
    lines = []
    for i in range(n):
        ctx = make_context(k=i + 1, turns=default_turns(answer=f"Tụi mình dùng Zorbex lần {i}."))
        lines.append(log_line(iid=f"m-live-{i}", ts=float(i + 1), context=ctx, call_id=f"c{i}"))
    path = tmp_path / "log.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path, picks.pick_points([path], n)


def _clients(log, **kw):
    return {"default": FakeClient("default", log, "Parasail", **kw), "pinned": FakeClient("pinned", log, "Friendli", **kw)}


def test_one_point_is_interleaved_default_pinned_default_pinned_with_exact_messages(tmp_path):
    _, (pt, *_) = _points(tmp_path, 1)
    log = []
    rows = list(R.replay_point(_clients(log), pt, 2, lambda: 0.0, 1.0))
    gen = [(a, m, i) for a, ag, m, i in log if ag == "interview"]
    assert [a for a, _, _ in gen] == ["default", "pinned", "default", "pinned"]
    assert all(m == pt.messages for _, m, _ in gen)                        # byte for byte as logged
    assert all(i == f"provider-check-{pt.id}" for _, _, i in gen)         # never the real session id
    assert [(r["arm"], r["run"]) for r in rows] == [("default", 1), ("pinned", 1), ("default", 2), ("pinned", 2)]


def test_row_carries_provider_latency_guard_and_derived_fields(tmp_path):
    _, (pt, *_) = _points(tmp_path, 1)
    log = []
    rows = list(R.replay_point(_clients(log, guard_ok=False), pt, 1, lambda: 0.0, 1.0))
    d, p = rows
    assert d["provider"] == "Parasail" and p["provider"] == "Friendli"
    assert d["ttft_s"] == 0.4 and d["total_s"] == 0.9 and d["move"] == "dig" and d["human"] is True
    assert d["guard_called"] and not d["guard_ok"] and d["guard_reasons"] == ["llm:F3"]
    assert d["guard_provider"] == "Parasail" and p["guard_provider"] == "Friendli"  # the guard runs on its own arm
    guard_arms = [a for a, ag, _, _ in log if ag == "guard"]
    assert guard_arms == ["default", "pinned"]
    assert d["error"] == "" and d["question"]


def test_a_failed_call_is_a_row_with_the_error_type_the_known_provider_and_no_retry(tmp_path):
    _, (pt, *_) = _points(tmp_path, 1)
    log = []
    rows = list(R.replay_point(_clients(log, fail=True), pt, 1, lambda: 0.0, 1.0))
    assert [r["error"] for r in rows] == ["LlmTimeout", "LlmTimeout"]
    assert [r["provider"] for r in rows] == ["Parasail", "Friendli"]
    assert rows[0]["total_s"] == 4.0 and rows[0]["ttft_s"] is None and not rows[0]["guard_called"]
    assert len([1 for _, ag, _, _ in log if ag == "interview"]) == 2      # one attempt per call


def test_replay_stops_before_a_call_when_the_cap_is_reached(tmp_path):
    _, pts_ = _points(tmp_path, 3)
    log = []
    rows, stopped = R.replay(pts_, 1, _clients(log), lambda: 1.0, 0.5, workers=1)
    assert rows == [] and stopped and log == []


def test_replay_runs_every_point_and_stops_on_a_client_budget_error(tmp_path):
    _, pts_ = _points(tmp_path, 3)
    log = []
    rows, stopped = R.replay(pts_, 1, _clients(log), lambda: 0.0, 1.0, workers=2)
    assert len(rows) == 6 and not stopped
    rows, stopped = R.replay(pts_, 1, _clients([], budget_after=1), lambda: 0.0, 1.0, workers=1)
    assert stopped and len(rows) < 6


def test_main_dry_run_writes_results_and_numbers_only_metrics(tmp_path, capsys):
    path, _ = _points(tmp_path, 2)
    out = tmp_path / "out"
    log = []
    factory = lambda out_dir, cap: (_clients(log), lambda: 0.004)  # noqa: E731
    code = R.main(["--points", "2", "--runs", "1", "--log", str(path), "--out", str(out)], client_factory=factory)
    assert code == 0
    rows = [json.loads(line) for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 4 and {r["arm"] for r in rows} == {"default", "pinned"}
    metrics = (out / "metrics.md").read_text(encoding="utf-8")
    assert "Friendli" in metrics and "Parasail" in metrics and "Zorbex" not in metrics
    stdout = capsys.readouterr().out
    assert "Zorbex" not in stdout and "$0.0040" in stdout


def test_main_refuses_a_folder_that_already_holds_a_run(tmp_path):
    path, _ = _points(tmp_path, 1)
    out = tmp_path / "out"
    out.mkdir()
    (out / "results.jsonl").write_text("x\n", encoding="utf-8")
    assert R.main(["--log", str(path), "--out", str(out)], client_factory=lambda *_: None) == 2


def test_a_hard_rule_block_makes_no_guard_call_and_the_row_says_so(tmp_path):
    _, (pt, *_) = _points(tmp_path, 1)
    log = []
    rows = list(R.replay_point(_clients(log, question="Bạn chọn Zorbex vì sao? Và sao nữa?"), pt, 1, lambda: 0.0, 1.0))
    assert [ag for _, ag, _, _ in log].count("guard") == 0
    for r in rows:
        assert not r["guard_called"] and r["guard_provider"] is None and r["guard_total_s"] is None
        assert not r["guard_ok"] and r["guard_reasons"] == ["not_one_question"]
