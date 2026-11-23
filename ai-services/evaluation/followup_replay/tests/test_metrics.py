from evaluation.followup_replay import metrics as M
from evaluation.followup_replay import points as P
from evaluation.followup_replay.tests.helpers import MAIN, default_turns, make_context


def _point(earlier, answer="Tụi mình dùng Zorbex với chỉ mục Quibble."):
    ctx = make_context(k=2, turns=[("agent", MAIN), ("cand", answer)])
    parsed = P.parse_context(ctx)
    return P.Point(id="p1", interview_id="s1", ts=1.0, human=True, user_message=ctx, logged_move="dig",
                   logged_question="x", main_number=2, earlier=earlier, parsed=parsed)


def test_derive_fields_template_kind_words_leak_and_repeat():
    pt = _point([(1, "steps"), (2, "why_chose")])
    f = M.derive_fields(pt, "dig", "Bạn dựa vào đâu để chọn Zorbex hay Kafka?")
    assert f["template"] is True and f["kind_regex"] == "why_chose"
    assert f["words"] == 9
    assert f["leak"] == ["kafka"]
    assert f["same_prev"] is True            # the last earlier follow-up was why_chose too
    assert f["same_prev_main"] is True       # and one of them was under the same main (K2)
    g = M.derive_fields(pt, "dig", "Khi làm phần đó, bạn gặp khó khăn gì?")
    assert g["same_prev"] is False and g["same_prev_main"] is False and g["leak"] == []


def test_derive_fields_no_earlier_follow_up_means_no_repeat_value():
    f = M.derive_fields(_point([]), "dig", "Bạn dựa vào đâu để chọn Zorbex?")
    assert f["same_prev"] is None and f["same_prev_main"] is None


def test_derive_fields_not_a_follow_up_has_no_text_metrics():
    f = M.derive_fields(_point([(2, "steps")]), "next", "Sang câu kế tiếp nhé.")
    assert f["template"] is None and f["kind_regex"] is None and f["leak"] is None and f["same_prev"] is None


def _row(version, move="dig", **kw):
    base = dict(point_id="p1", version=version, run=1, human=True, move=move, kind="", error="",
                guard_called=True, guard_ok=True, guard_reasons=[], words=10, template=False, kind_regex=None,
                leak=[], same_prev=None, same_prev_main=None)
    base.update(kw)
    return base


ROWS = [
    _row("v7", template=True, kind_regex="why_chose", same_prev=True, same_prev_main=True, words=8),
    _row("v7", template=True, kind_regex="why_chose", same_prev=False, same_prev_main=None, words=12,
         guard_ok=False, guard_reasons=["llm:F3"]),
    _row("v7", move="next", template=None, kind_regex=None, leak=None, same_prev=None, guard_called=False),
    _row("v7", error="LlmOutputError", move="", guard_called=False),
    _row("v8", kind="steps", kind_regex="steps", template=False, same_prev=False, words=10),
    _row("v8", kind="result", kind_regex="result", template=False, same_prev=False, words=14, leak=["kafka"],
         guard_ok=False, guard_reasons=["too_long", "llm:F3"]),
    _row("v8", human=False, kind="", kind_regex=None, template=False, words=6),
]


def test_summarize_one_version():
    s = M.summarize([r for r in ROWS if r["version"] == "v7"])
    assert s["outputs"] == 4 and s["errors"] == 1 and s["valid"] == 3
    assert s["follow"] == 2
    assert s["template_share"] == 1.0
    assert s["kind_share"]["why_chose"] == 1.0
    assert s["same_prev"] == (1, 2)           # one same of two with a previous
    assert s["same_prev_main"] == (1, 1)
    assert s["guard_blocked"] == (1, 2)       # guard ran on two outputs (the "next" one is not guarded)
    assert s["f_types"] == {"F3": 1}
    assert s["guard_errors"] == 0
    assert s["leak_rate"] == 0.0
    assert s["words_mean"] == 10 and s["words_median"] == 10
    assert s["moves"] == {"dig": 2, "next": 1}


def test_summarize_v8_counts_hard_rules_and_model_kinds():
    s = M.summarize([r for r in ROWS if r["version"] == "v8"])
    assert s["follow"] == 3
    assert s["model_kind_share"] == 2 / 3
    assert s["guard_blocked"] == (1, 3)
    assert s["f_types"] == {"F3": 1} and s["hard_rules"] == {"too_long": 1}
    assert s["leak_rate"] == 1 / 3
    assert s["kind_share"]["other"] == 1 / 3


def test_summarize_empty_does_not_divide_by_zero():
    s = M.summarize([])
    assert s["outputs"] == 0 and s["template_share"] is None and s["words_mean"] is None


def test_format_metrics_has_both_sets_and_only_numbers():
    md = M.format_metrics(ROWS, meta={"points": 3, "runs": 2, "spent_usd": 0.1234, "stopped": False})
    assert "người thật" in md and "tất cả" in md
    assert "v7" in md and "v8" in md
    assert "100%" in md                      # v7 template share
    assert "F3" in md and "too_long" in md
    assert "0.1234" in md
    assert "kafka" not in md.lower()  # numbers and codes only: never the leaked words themselves


def test_format_metrics_human_only_set():
    md = M.format_metrics([r for r in ROWS if r["human"]], meta={"points": 2, "runs": 1, "spent_usd": 0.0, "stopped": True},
                          sets=("human",))
    assert "người thật" in md and "tất cả" not in md and "DỪNG" in md
