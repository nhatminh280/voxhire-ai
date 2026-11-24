import json
import threading
from types import SimpleNamespace

import pytest

from app.agents.interview_core.agent import TAIL
from app.agents.interview_core.prompts import load_interview_prompt
from app.llm.errors import LlmBudgetExceeded, LlmConfigError
from evaluation.followup_replay import run as R
from evaluation.followup_replay.tests.helpers import MAIN, default_turns, log_line, make_context


class FakeClient:
    """Answers generation calls by the system prompt (v8 gets a kind) and guard calls by result type."""

    def __init__(self, guard_ok=True, fail_on=None, budget_after=None):
        self.calls = []
        self.guard_ok = guard_ok
        self.fail_on = fail_on
        self.budget_after = budget_after
        self.lock = threading.Lock()

    def call_with_record(self, agent, messages, result_type, *, interview_id=None):
        with self.lock:
            self.calls.append((agent, messages, result_type.__name__, interview_id))
            n = len(self.calls)
        if self.budget_after is not None and n > self.budget_after:
            raise LlmBudgetExceeded("cap")
        rec = SimpleNamespace(total_s=0.1, call_id=f"id{n}", model="gen-m", cost_usd=0.001)
        if result_type.__name__ == "GuardVerdict":
            return result_type(ok=self.guard_ok, types=[] if self.guard_ok else ["F3"], reason="r"), rec
        if self.fail_on == "config":
            raise LlmConfigError("no key")
        if self.fail_on == "gen":
            raise ValueError("bad output")
        if "kind" in result_type.model_fields:
            return result_type(move="dig", focus="dùng Zorbex", kind="steps",
                               question="Bạn đã làm theo những bước nào để chọn Zorbex?"), rec
        return result_type(move="dig", question="Bạn dựa vào đâu để chọn Zorbex?"), rec


def _logs(tmp_path, n=2):
    lines = []
    for i in range(n):
        ctx = make_context(k=i + 1, turns=default_turns(answer=f"Tụi mình dùng Zorbex lần {i}."))
        lines.append(log_line(iid=f"m-live-{i}", ts=float(i + 1), context=ctx, question="Bạn dựa vào đâu để chọn Zorbex?"))
    path = tmp_path / "log.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _factory(client):
    return lambda out_dir, cap: (client, lambda: 0.002 * len(client.calls))


def test_replay_one_swaps_only_the_system_prompt_and_adds_the_kinds_line_for_v8(tmp_path):
    from evaluation.followup_replay import points as P
    pt = P.build_points([_logs(tmp_path, 1)], P.HUMAN_PREFIXES)[0]
    pt.earlier = [(1, "why_chose"), (1, "steps")]
    client = FakeClient()
    r7 = R.replay_one(client, pt, "v7", 1)
    r8 = R.replay_one(client, pt, "v8", 1)
    (a7, m7, t7, _), (_, m8, t8, _) = [c for c in client.calls if c[2] != "GuardVerdict"]
    assert m7[0]["content"] == load_interview_prompt("v7", "qa") and m8[0]["content"] == load_interview_prompt("v8", "qa")
    assert m7[1]["content"] == pt.user_message                              # byte for byte
    assert m8[1]["content"] == pt.user_message.replace(
        "\n\n**Lượt thoại**", "\n- **Kiểu hỏi tiếp đã dùng:** why_chose, steps (gần nhất: steps).\n\n**Lượt thoại**")
    assert a7 == "interview" and r7["version"] == "v7" and r8["kind"] == "steps" and r7["kind"] == ""
    assert r8["kind_regex"] == "steps" and r7["template"] is True and r7["human"] is True
    assert r8["focus"] == "dùng Zorbex" and (r8["focus_found"], r8["focus_words"]) == (2, 2) and r7["focus"] == ""
    assert r7["guard_called"] and r7["guard_ok"] and r7["error"] == ""
    assert all(c[3] == f"replay-{pt.id}" for c in client.calls)            # never the real session id


def test_replay_one_guard_sees_the_same_context_and_earlier_questions(tmp_path):
    from evaluation.followup_replay import points as P
    pt = P.build_points([_logs(tmp_path, 1)], P.HUMAN_PREFIXES)[0]
    client = FakeClient(guard_ok=False)
    row = R.replay_one(client, pt, "v8", 1)
    guard_msg = next(c[1] for c in client.calls if c[2] == "GuardVerdict")
    assert guard_msg[1]["content"].startswith(pt.context.split("\n\n**Lượt thoại**")[0])
    assert "Câu agent định nói (nước đi dig)" in guard_msg[1]["content"]
    assert row["guard_ok"] is False and row["guard_reasons"] == ["llm:F3"]


def test_replay_one_hard_rule_blocks_without_a_guard_call(tmp_path):
    from evaluation.followup_replay import points as P
    pt = P.build_points([_logs(tmp_path, 1)], P.HUMAN_PREFIXES)[0]

    class TwoQuestions(FakeClient):
        def call_with_record(self, agent, messages, result_type, **kw):
            out, rec = super().call_with_record(agent, messages, result_type, **kw)
            if result_type.__name__ != "GuardVerdict":
                out = result_type(**{**out.model_dump(), "question": "Hỏi một? Hỏi hai?"})
            return out, rec

    client = TwoQuestions()
    row = R.replay_one(client, pt, "v7", 1)
    assert row["guard_ok"] is False and row["guard_reasons"] == ["not_one_question"]
    assert all(c[2] != "GuardVerdict" for c in client.calls)


def test_replay_one_an_output_error_is_a_row_not_a_crash(tmp_path):
    from evaluation.followup_replay import points as P
    pt = P.build_points([_logs(tmp_path, 1)], P.HUMAN_PREFIXES)[0]
    row = R.replay_one(FakeClient(fail_on="gen"), pt, "v7", 1)
    assert row["error"] == "ValueError" and row["question"] == "" and not row["guard_called"]
    with pytest.raises(LlmConfigError):
        R.replay_one(FakeClient(fail_on="config"), pt, "v7", 1)


def test_replay_one_retries_a_timeout_once(tmp_path):
    from app.llm.errors import LlmTimeout
    from evaluation.followup_replay import points as P
    pt = P.build_points([_logs(tmp_path, 1)], P.HUMAN_PREFIXES)[0]

    class Flaky(FakeClient):
        def __init__(self, fails):
            super().__init__()
            self.fails = fails

        def call_with_record(self, agent, messages, result_type, **kw):
            if result_type.__name__ != "GuardVerdict" and self.fails > 0:
                self.fails -= 1
                raise LlmTimeout("slow")
            return super().call_with_record(agent, messages, result_type, **kw)

    ok = R.replay_one(Flaky(1), pt, "v7", 1)
    assert ok["error"] == "" and ok["attempts"] == 2 and ok["question"]
    bad = R.replay_one(Flaky(5), pt, "v7", 1)
    assert bad["error"] == "LlmTimeout" and bad["attempts"] == 2 and bad["question"] == ""


def test_replay_stops_at_the_budget_and_keeps_rounds_even(tmp_path):
    from evaluation.followup_replay import points as P
    pts = P.build_points([_logs(tmp_path, 3)], P.HUMAN_PREFIXES)
    client = FakeClient()
    spent = lambda: 0.002 * len(client.calls)
    rows, stopped = R.replay(pts, 2, client, spent, cap=0.01, workers=1)
    assert stopped and 0 < len(rows) < 3 * 2 * 2
    # round by round: run 1 of every point/version comes before run 2
    assert [r["run"] for r in rows] == sorted(r["run"] for r in rows)


def test_replay_runs_everything_when_the_budget_allows(tmp_path):
    from evaluation.followup_replay import points as P
    pts = P.build_points([_logs(tmp_path, 3)], P.HUMAN_PREFIXES)
    rows, stopped = R.replay(pts, 2, FakeClient(), lambda: 0.0, cap=1.0, workers=3)
    assert not stopped and len(rows) == 3 * 2 * 2
    assert {(r["version"], r["run"]) for r in rows} == {("v7", 1), ("v7", 2), ("v8", 1), ("v8", 2)}


def test_replay_budget_error_from_the_client_stops_the_run(tmp_path):
    from evaluation.followup_replay import points as P
    pts = P.build_points([_logs(tmp_path, 3)], P.HUMAN_PREFIXES)
    rows, stopped = R.replay(pts, 2, FakeClient(budget_after=3), lambda: 0.0, cap=1.0, workers=1)
    assert stopped and len(rows) < 12


def test_main_writes_the_outputs_and_prints_no_candidate_words(tmp_path, capsys):
    log = _logs(tmp_path, 3)
    out = tmp_path / "out"
    code = R.main(["--log", str(log), "--out", str(out), "--runs", "2", "--budget", "0.5", "--workers", "2",
                   "--set", "all", "--judge-points", "2"], client_factory=_factory(FakeClient()))
    assert code == 0
    shown = capsys.readouterr().out
    for word in ("Zorbex", "Quibble", MAIN, "Tụi mình"):
        assert word not in shown
    rows = [json.loads(l) for l in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 3 * 2 * 2
    assert "Replay câu hỏi thêm" in (out / "metrics.md").read_text(encoding="utf-8")
    html = (out / "judge.html").read_text(encoding="utf-8")
    assert html.count('class="card"') == 2 and "v7" not in html.lower() and "v8" not in html.lower()
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    assert len(key["points"]) == 2 and all(sorted(v.values()) == ["v7", "v8"] for v in key["points"].values())
    assert "v7" not in html and json.dumps(key["points"]) not in html
    pairs = [json.loads(l) for l in (out / "pairs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [p["point_id"] for p in pairs] == list(key["points"])
    assert all("v7" not in json.dumps(p) and "v8" not in json.dumps(p) for p in pairs)


def test_main_set_human_and_limit(tmp_path, capsys):
    log = tmp_path / "log.jsonl"
    lines = [log_line(iid="m-a", ts=1.0, context=make_context(k=1, turns=default_turns())),
             log_line(iid="bot-b", ts=2.0, context=make_context(k=2, turns=default_turns())),
             log_line(iid="m-c", ts=3.0, context=make_context(k=3, turns=default_turns()))]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = tmp_path / "out"
    client = FakeClient()
    R.main(["--log", str(log), "--out", str(out), "--runs", "1", "--set", "human", "--limit", "1"],
           client_factory=_factory(client))
    rows = [json.loads(l) for l in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2 and all(r["human"] for r in rows)


def test_main_refuses_to_overwrite_an_existing_results_file(tmp_path, capsys):
    out = tmp_path / "out"
    out.mkdir()
    (out / "results.jsonl").write_text('{"keep": 1}\n', encoding="utf-8")
    code = R.main(["--log", str(_logs(tmp_path, 2)), "--out", str(out), "--runs", "1"], client_factory=_factory(FakeClient()))
    assert code == 2 and (out / "results.jsonl").read_text(encoding="utf-8") == '{"keep": 1}\n'


def test_default_out_is_a_new_timestamped_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "OUT_DIR", tmp_path / "out")
    R.main(["--log", str(_logs(tmp_path, 2)), "--runs", "1", "--judge-points", "1"], client_factory=_factory(FakeClient()))
    R.main(["--log", str(_logs(tmp_path, 2)), "--runs", "1", "--judge-points", "1"], client_factory=_factory(FakeClient()))
    runs = sorted((tmp_path / "out").glob("run-*"))
    assert runs and all((r / "metrics.md").exists() for r in runs)


def test_metrics_report_says_what_was_dropped_from_the_page(tmp_path):
    out = tmp_path / "out"
    R.main(["--log", str(_logs(tmp_path, 3)), "--out", str(out), "--runs", "1", "--judge-points", "2"], client_factory=_factory(FakeClient()))
    md = (out / "metrics.md").read_text(encoding="utf-8")
    assert "2 điểm" in md and "1 điểm vượt" in md


def test_shared_script_sessions_are_flagged(tmp_path):
    from evaluation.followup_replay import points as P
    assert P.is_shared_script("m-stt5b-1795247485") and P.is_shared_script("m-r4c-1795449095")
    assert not P.is_shared_script("m-ai-1795161928") and not P.is_shared_script("f2032b32-c55b")


def test_main_set_clean_keeps_shared_script_and_recent_person_sessions(tmp_path, monkeypatch, capsys):
    from evaluation.followup_replay import points as P
    monkeypatch.setattr(P, "readable", lambda text: "lộn xộn" not in text)
    after, before = P.CLEAN_SINCE + 100, P.CLEAN_SINCE - 100
    log = tmp_path / "log.jsonl"
    lines = [log_line(iid="m-stt6-1", ts=before, context=make_context(k=1, turns=default_turns())),
             log_line(iid="m-live-2", ts=after, context=make_context(k=2, turns=default_turns())),
             log_line(iid="m-live-3", ts=before, context=make_context(k=3, turns=default_turns())),
             log_line(iid="bot-4", ts=after, context=make_context(k=4, turns=default_turns())),
             log_line(iid="m-r4c-5", ts=after, context=make_context(k=5, turns=default_turns(answer="lộn xộn quá")))]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = tmp_path / "out"
    assert R.main(["--log", str(log), "--out", str(out), "--runs", "1", "--set", "clean"],
                  client_factory=_factory(FakeClient())) == 0
    rows = [json.loads(l) for l in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2 * 2  # m-stt6-1 and m-live-2, both versions
    md = (out / "metrics.md").read_text(encoding="utf-8")
    assert "## Bộ sạch" in md and "2026-11-21" in md and "85%" in md


def test_main_set_clean_without_the_word_list_stops(tmp_path, monkeypatch, capsys):
    from evaluation.followup_replay import classify as C
    monkeypatch.setattr(C, "VI_WORDS_PATH", tmp_path / "missing.txt")
    code = R.main(["--log", str(_logs(tmp_path, 1)), "--out", str(tmp_path / "out"), "--set", "clean"],
                  client_factory=_factory(FakeClient()))
    assert code == 1 and "vi_words" in capsys.readouterr().out


def test_main_versions_picks_the_compared_pair(tmp_path):
    out = tmp_path / "out"
    client = FakeClient()
    assert R.main(["--log", str(_logs(tmp_path, 3)), "--out", str(out), "--runs", "1", "--versions", "v7,v9"],
                  client_factory=_factory(client)) == 0
    rows = [json.loads(l) for l in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {r["version"] for r in rows} == {"v7", "v9"} and len(rows) == 3 * 2
    v9 = next(r for r in rows if r["version"] == "v9")
    assert v9["focus"] == "dùng Zorbex" and v9["kind"] == "steps" and v9["verbatim"] is None  # v9 has no examples
    systems = {c[1][0]["content"] for c in client.calls if c[2] != "GuardVerdict"}
    assert systems == {load_interview_prompt("v7", "qa"), load_interview_prompt("v9", "qa")}
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    assert key["versions"] == ["v7", "v9"] and all(sorted(v.values()) == ["v7", "v9"] for v in key["points"].values())
    md = (out / "metrics.md").read_text(encoding="utf-8")
    assert "v7 so với v9" in md and "v9 chạy lại" in md and "v8" not in md
    html = (out / "judge.html").read_text(encoding="utf-8")
    assert "v9" not in html and "v7" not in html


@pytest.mark.parametrize("bad", ["v7", "v7,v99", "v7,v7", "v7,v8,v9"])
def test_main_versions_must_be_two_known_versions(bad, tmp_path):
    with pytest.raises(SystemExit):
        R.main(["--log", str(_logs(tmp_path, 1)), "--out", str(tmp_path / "o"), "--versions", bad],
               client_factory=_factory(FakeClient()))


def test_main_versions_v10_replays_without_focus(tmp_path):
    out = tmp_path / "out"
    client = FakeClient()
    assert R.main(["--log", str(_logs(tmp_path, 2)), "--out", str(out), "--runs", "1", "--versions", "v9,v10"],
                  client_factory=_factory(client)) == 0
    rows = [json.loads(l) for l in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    v10 = next(r for r in rows if r["version"] == "v10")
    assert v10["kind"] == "steps" and v10["focus"] == "" and v10["error"] == ""
    assert any(r["version"] == "v9" and r["focus"] == "dùng Zorbex" for r in rows)
