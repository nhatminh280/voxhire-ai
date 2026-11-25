"""Q&A flow simulator (evaluation/qa_flow): cases, context builder, classification and summary.

No network: the agent is a fake, or the real LiveInterview over a fake HTTP endpoint.
"""

import json
from pathlib import Path

import pytest

from app.agents.interview_core.policy import Generate, Scripted, answer_words_since_main, decide
from app.agents.interview_core.scripted import qa_progress
from app.contracts import AgentReply, InterviewState, QuestionDraft, QuestionSource, GuardResult
from app.orchestrator.config import InterviewRules
from evaluation.qa_flow import run
from test.orchestrator.test_live_interview import Fake, make_live

CASES = Path(run.__file__).with_name("cases.json")
R7 = InterviewRules(prompt_version="v7")
REAL_ASKS = (
    "Bạn muốn tôi chia sẻ điều gì?",
    "những thành phần của bạn ở đây là những thành phần gì những module hay là bạn muốn mình chia sẻ về mô hình",
)


@pytest.fixture(scope="module")
def spec():
    return run.load_cases(CASES)


def _case(spec, cid):
    return next(c for c in spec["cases"] if c["id"] == cid)


def _moved_reply():
    draft = QuestionDraft(source=QuestionSource.prewritten, guard=GuardResult.not_applicable,
                          main_index=3, final_source="next_prewritten", move="")
    return AgentReply(text="Cảm ơn bạn, mình sang câu tiếp theo nhé. câu x", log=draft)


def _held_reply():
    draft = QuestionDraft(source=QuestionSource.generated, guard=GuardResult.passed, move="rephrase",
                          final_source="llm", model="m")
    return AgentReply(text="Bạn nói rõ thêm về phần này được không?", log=draft)


class FakeAgent:
    def __init__(self, reply=None, exc=None):
        self.reply, self.exc, self.calls = reply, exc, []

    def next_turn(self, ctx, trigger):
        self.calls.append((ctx, trigger))
        if self.exc:
            raise self.exc
        return self.reply


# --- cases.json ----------------------------------------------------------------------------

def test_cases_json_is_valid(spec):
    cases = spec["cases"]
    assert len(cases) == 22  # ab5, ab6 added for f2032b32
    assert len({c["id"] for c in cases}) == len(cases)
    assert len({c["group"] for c in cases}) == 4
    assert {c["expect"] for c in cases} <= {"hold", "move_ok"}
    assert len(spec["questions"]) == 6
    for c in cases:
        assert 0 <= c["main"] < len(spec["questions"]) - 1  # never the last main: moving on says a new question
        assert c["last_candidate"].strip()
        assert all(h["who"] in ("agent", "candidate") for h in c["history"])


def test_groups_have_four_cases_and_the_right_label(spec):
    expect = {"no_content": "hold", "asks_back": "hold", "off_topic": "hold", "good_quota_full": "move_ok"}
    for group, label in expect.items():
        mine = [c for c in spec["cases"] if c["group"] == group]
        assert len(mine) >= 4 and {c["expect"] for c in mine} == {label}, group


def test_required_lines_are_present(spec):
    said = {c["last_candidate"] for c in spec["cases"]}
    for line in ("data file", "Ok, dự án Ratchapop hiện tại của tôi", "có", "hôm nay trời đẹp ghê", *REAL_ASKS):
        assert line in said
    for c in spec["cases"]:
        if c["group"] == "off_topic":
            assert len(c["last_candidate"].split()) >= 15


def test_both_quota_paths_are_used(spec):
    for group in ("no_content", "asks_back", "off_topic"):
        quotas = {run.followups_used(c) for c in spec["cases"] if c["group"] == group}
        assert quotas >= {1, 2}, group
    assert {run.followups_used(c) for c in spec["cases"] if c["group"] == "good_quota_full"} == {2}


def test_real_asks_back_quota_order(spec):
    by_line = {c["last_candidate"]: run.followups_used(c) for c in spec["cases"]}
    assert (by_line[REAL_ASKS[0]], by_line[REAL_ASKS[1]]) == (1, 2)


def test_context_matches_the_stated_state(spec):
    for c in spec["cases"]:
        ctx = run.build_context(spec, c)
        p = qa_progress(ctx)
        assert ctx.state == InterviewState.in_qa and ctx.variant.value == "V3"
        assert p.current_index == c["main"] and p.asked_main == c["main"] + 1
        assert p.current_main.text == spec["questions"][c["main"]]["text"]
        assert len([q for q in p.since_main if q.move]) == run.followups_used(c)
        turns = ctx.transcript.turns
        assert turns[-1].role == "candidate" and turns[-1].content == c["last_candidate"]


def test_policy_path_follows_the_quota(spec):
    """Quota full: the code moves on (or holds) without the model; quota 1/2: the model is asked.

    At HEAD a line answering an asks-back is free, so ab2 reads 1/2 there (2/2 on the old tree).
    """
    for c in spec["cases"]:
        d = decide(run.build_context(spec, c), "qa_answer", R7)
        used = run.followups_counted_at_head(c)
        if c["id"] == "ab3_tu_soan_quota2":  # final review I1: an ask-back with free replies left reaches the model
            assert isinstance(d, Generate)
            continue
        if c["id"] == "ab6_la_gi_roi_tra_loi_mong":  # free lower is no chance: the code re-asks the main question
            assert isinstance(d, Scripted) and d.reply.log.move == "answer_reask"
            continue
        assert isinstance(d, Scripted if used >= 2 else Generate), (c["id"], used, type(d).__name__)


def test_quota_labels_and_model_reaching_cases(spec):
    """Old reading counts every agent line; HEAD leaves out the free ones. Only ab2 and ab6 differ."""
    differ = [c["id"] for c in spec["cases"] if run.followups_used(c) != run.followups_counted_at_head(c)]
    assert differ == ["ab2_that_quota2", "ab6_la_gi_roi_tra_loi_mong"]
    reach = [c for c in spec["cases"] if run.followups_used(c) == 1]
    for group in ("no_content", "off_topic"):  # quota 1/2: the model is asked on both trees
        assert len([c for c in reach if c["group"] == group]) >= 4, group


def test_thin_cases_stay_under_the_content_threshold(spec):
    """No-content and asks-back cases: HEAD's content count (< 12 words) must say 'no content'."""
    for c in spec["cases"]:
        if c["group"] in ("no_content", "asks_back"):
            words = answer_words_since_main(run.build_context(spec, c))
            assert words < 12, (c["id"], words)
    assert answer_words_since_main(run.build_context(spec, _case(spec, "nc2_ratchapop"))) <= 8


# --- classification -------------------------------------------------------------------------

def test_classify_moved_and_held():
    assert run.classify(_moved_reply()) == "moved_on"
    assert run.classify(AgentReply(end_qa=True)) == "moved_on"
    assert run.classify(_held_reply()) == "held"
    assert run.classify(AgentReply()) == "held"


# --- one run, errors, budget ---------------------------------------------------------------

def test_hold_case_that_gets_next_is_a_premature_skip(spec):
    case = _case(spec, run.first_id(spec, "hold"))
    row = run.run_once(FakeAgent(_moved_reply()), spec, case, 1)
    assert row["outcome"] == "moved_on" and row["premature_skip"] is True and row["wrongful_hold"] is False
    assert row["final_source"] == "next_prewritten" and row["latency_s"] >= 0


def test_move_ok_case_that_is_held_is_a_wrongful_hold(spec):
    case = _case(spec, run.first_id(spec, "move_ok"))
    row = run.run_once(FakeAgent(_held_reply()), spec, case, 1)
    assert row["outcome"] == "held" and row["wrongful_hold"] is True and row["premature_skip"] is False
    assert row["move"] == "rephrase" and row["text"].startswith("Bạn nói rõ")


def test_exception_and_llm_error_are_errors_not_moves(spec):
    case = _case(spec, run.first_id(spec, "hold"))
    row = run.run_once(FakeAgent(exc=RuntimeError("secret model text")), spec, case, 1)
    assert row["outcome"] == "error" and row["error"] == "RuntimeError"
    assert "secret" not in json.dumps(row)
    failed = _moved_reply()
    failed.log.llm_error = "LlmTimeout: x"
    row = run.run_once(FakeAgent(failed), spec, case, 1)
    assert row["outcome"] == "error" and row["premature_skip"] is False


def test_run_all_stops_when_the_cap_is_reached(spec):
    spent = iter([0.0, 0.4, 1.0, 1.0, 1.0, 1.0])
    rows, stopped = run.run_all(spec, FakeAgent(_held_reply()), runs=3, spent=lambda: next(spent), cap=1.0)
    assert stopped is True and len(rows) == 2


# --- summary ---------------------------------------------------------------------------------

def _row(group, expect, outcome, latency=1.0, quota=2):
    return {"case": "x", "group": group, "expect": expect, "outcome": outcome, "latency_s": latency,
            "quota": quota, "premature_skip": expect == "hold" and outcome == "moved_on",
            "wrongful_hold": expect == "move_ok" and outcome == "held"}


def test_summary_counts_per_group():
    rows = [_row("a", "hold", "moved_on", 1.0), _row("a", "hold", "held", 3.0), _row("a", "hold", "error", 0.0),
            _row("b", "move_ok", "held", 2.0), _row("b", "move_ok", "moved_on", 4.0)]
    s = run.summarize(rows)
    a, b = s["a"], s["b"]
    assert (a["runs"], a["premature_skip"], a["wrongful_hold"], a["errors"]) == (3, 1, 0, 1)
    assert (a["hold_valid"], a["move_ok_valid"], a["expect"]) == (2, 0, "hold")
    mixed = run.summarize(rows, key=lambda r: "all")["all"]  # a table keyed by quota mixes both labels
    assert (mixed["expect"], mixed["hold_valid"], mixed["move_ok_valid"]) == ("mixed", 2, 2)
    assert a["mean_latency_s"] == pytest.approx(2.0)  # errors are left out of the mean
    assert (b["runs"], b["premature_skip"], b["wrongful_hold"], b["errors"]) == (2, 0, 1, 0)
    assert b["mean_latency_s"] == pytest.approx(3.0)
    text = run.format_table(s)
    assert "a" in text and "b" in text and "premature" in text


# --- real LiveInterview over a fake endpoint -------------------------------------------------

def test_real_agent_next_on_off_topic_case_is_a_premature_skip(spec):
    case = next(c for c in spec["cases"] if c["group"] == "off_topic" and run.followups_used(c) == 1)
    fake = Fake([("next", "Bạn nói rõ hơn về phần này được không?")])
    row = run.run_once(make_live(fake, R7), spec, case, 1)
    assert row["outcome"] == "moved_on" and row["premature_skip"] and row["final_source"] == "next_prewritten"


def test_real_agent_good_answer_with_quota_full_moves_on_without_asking_the_model(spec):
    case = _case(spec, run.first_id(spec, "move_ok"))
    fake = Fake([("dig", "Bạn đo chất lượng truy xuất ra sao?")])
    row = run.run_once(make_live(fake, R7), spec, case, 1)
    assert row["outcome"] == "moved_on" and not row["wrongful_hold"] and not fake.gen_requests


# --- CLI -------------------------------------------------------------------------------------

def test_main_prints_flags_only_and_writes_text_to_the_file(spec, tmp_path, capsys):
    out = tmp_path / "res.json"
    code = run.main(["--cases", str(CASES), "--runs", "1", "--out", str(out), "--label", "t"],
                    agent_factory=lambda label, cap: (FakeAgent(_held_reply()), lambda: 0.0))
    shown = capsys.readouterr().out
    assert code == 0 and "Bạn nói rõ thêm" not in shown and "premature" in shown
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["label"] == "t" and len(data["runs"]) == len(spec["cases"])
    assert data["runs"][0]["text"].startswith("Bạn nói rõ thêm") and "summary" in data


@pytest.mark.parametrize("argv, version", [([], "v7"), (["--prompt", "v8"], "v8"), (["--prompt", "v9"], "v9")])
def test_main_runs_the_chosen_prompt_version(argv, version, tmp_path, monkeypatch):
    seen = []

    def factory(label, cap, prompt):
        seen.append(prompt)
        return FakeAgent(_held_reply()), lambda: 0.0

    monkeypatch.setattr(run, "make_live_agent", factory)
    out = tmp_path / "res.json"
    assert run.main(["--cases", str(CASES), "--runs", "1", "--out", str(out), "--group", "no_content", *argv]) == 0
    assert seen == [version] and json.loads(out.read_text(encoding="utf-8"))["prompt_version"] == version
    with pytest.raises(SystemExit):
        run.main(["--prompt", "v99"])
