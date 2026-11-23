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
    assert f["words"] == 9 and f["verbatim"] is False
    assert f["leak"] == ["kafka"]
    assert f["same_prev"] is True            # the last earlier follow-up was why_chose too
    assert f["same_prev_main"] is True       # and one of them was under the same main (K2)
    g = M.derive_fields(pt, "dig", "Khi làm phần đó, bạn gặp khó khăn gì?")
    assert g["same_prev"] is False and g["same_prev_main"] is False and g["leak"] == []


def test_derive_fields_verbatim_prompt_example():
    f = M.derive_fields(_point([]), "dig", "Vì sao bạn dùng Zorbex cho việc này?")
    assert f["verbatim"] is True and f["kind_regex"] == "why_chose" and f["template"] is False


def test_derive_fields_yes_no_focus_and_thin_answer(monkeypatch):
    monkeypatch.setattr(M, "readable", lambda text: False)
    f = M.derive_fields(_point([]), "dig", "Bạn có thể nói rõ hơn về Zorbex không?", focus="chỉ mục Quibble")
    assert f["yes_no"] is True and f["thin_answer"] is True
    assert (f["focus_found"], f["focus_words"]) == (3, 3)
    g = M.derive_fields(_point([]), "dig", "Bạn đo Zorbex thế nào?", focus="chia nhỏ văn bản")
    assert g["yes_no"] is False and (g["focus_found"], g["focus_words"]) == (0, 4)
    h = M.derive_fields(_point([]), "next", "Sang câu kế tiếp nhé.", focus="Zorbex")  # not a follow-up
    assert h["yes_no"] is None and h["focus_words"] is None and h["thin_answer"] is True
    assert M.derive_fields(_point([]), "dig", "Bạn đo Zorbex thế nào?")["focus_words"] is None  # no focus


def test_derive_fields_no_earlier_follow_up_means_no_repeat_value():
    f = M.derive_fields(_point([]), "dig", "Bạn dựa vào đâu để chọn Zorbex?")
    assert f["same_prev"] is None and f["same_prev_main"] is None


def test_derive_fields_not_a_follow_up_has_no_text_metrics():
    f = M.derive_fields(_point([(2, "steps")]), "next", "Sang câu kế tiếp nhé.")
    assert f["verbatim"] is None and f["template"] is None and f["kind_regex"] is None and f["leak"] is None and f["same_prev"] is None


def _row(version, move="dig", **kw):
    base = dict(point_id="p1", version=version, run=1, human=True, shared=False, verbatim=False, move=move, kind="", error="",
                guard_called=True, guard_ok=True, guard_reasons=[], words=10, template=False, kind_regex=None,
                leak=[], same_prev=None, same_prev_main=None, yes_no=False, thin_answer=False, focus="",
                focus_found=None, focus_words=None)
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


def test_summarize_verbatim_and_kind_fill_use_dig_and_clarify_only():
    rows = [
        _row("v8", kind="steps", kind_regex="steps", verbatim=True),
        _row("v8", move="clarify", kind="", kind_regex="result"),
        _row("v8", move="challenge", kind="", kind_regex=None),   # a challenge never carries a kind
        _row("v8", kind="own_role", kind_regex="result"),         # model and regex disagree
        _row("v8", kind="difficulty", kind_regex=None),           # regex has no opinion: not comparable
    ]
    s = M.summarize(rows)
    assert s["verbatim_share"] == 1 / 5
    assert s["model_kind_share"] == 3 / 4                         # dig/clarify only: 3 of 4 filled
    assert s["declared_kinds"] == {"steps": 1, "own_role": 1, "difficulty": 1}
    assert s["kind_agree"] == (1, 2)                              # comparable: steps=steps, own_role!=result
    assert s["max_declared_kind"] == ("difficulty", 1 / 3)        # ties: first by name; share of declared kinds


def test_max_declared_kind_share_row_is_v8_only():
    rows = [_row("v8", kind=k, kind_regex=k) for k in ("steps", "steps", "steps", "result")]
    assert M.summarize(rows)["max_declared_kind"] == ("steps", 0.75)
    assert M.summarize([_row("v7")])["max_declared_kind"] is None
    md = M.format_metrics(rows + [_row("v7")], meta={"points": 1, "runs": 1, "spent_usd": 0.0, "stopped": False},
                          sets=("all",))
    row = next(ln for ln in md.splitlines() if ln.startswith("| kiểu chiếm nhiều nhất"))
    assert "steps 75%" in row and row.count("| -") >= 1
    assert "không tính" in md and "vì sao chọn\"" not in md  # template label no longer counts a plain "vì sao"


def test_format_metrics_reports_new_rows_notes_and_shared_script_sessions():
    rows = ROWS + [_row("v7", shared=True), _row("v8", shared=True, human=True)]
    meta = {"points": 3, "runs": 1, "spent_usd": 0.0, "stopped": False,
            "judge": {"eligible": 5, "missing_version": 2, "over_cap": 1, "shown": 4}}
    md = M.format_metrics(rows, meta)
    assert "chung kịch bản" in md and "độc lập" in md
    assert "nguyên văn" in md and "model tự gắn kind" in md and "khớp regex" in md
    assert "chỉ agent `interview`" in md and "không chạy model dự phòng" in md
    assert "guard chỉ thấy dòng kiểu hỏi tiếp ở v8" in md
    assert "4 điểm" in md and "2 điểm thiếu" in md and "1 điểm vượt" in md


def test_summarize_yes_no_focus_and_thin_answers():
    rows = [
        _row("v8", yes_no=True, focus="Zorbex", focus_found=1, focus_words=1),
        _row("v8", move="clarify", focus="chia nhỏ văn bản", focus_found=1, focus_words=4, thin_answer=True),
        _row("v8", move="rephrase", thin_answer=True, yes_no=None),
        _row("v8", move="dig", thin_answer=True),
        _row("v8", move="challenge", yes_no=False),
    ]
    s = M.summarize(rows)
    assert s["yes_no_share"] == 1 / 4                 # follow-ups: dig, clarify, dig, challenge
    assert s["focus_fill"] == (2, 3)                  # dig/clarify with a focus
    assert s["focus_grounded"] == (2, 5)              # focus words found in the last answer, pooled
    assert s["thin_asked_again"] == (2, 3)            # thin/garbled answer → clarify or rephrase
    md = M.format_metrics(rows + [_row("v7", yes_no=True)], meta={"points": 1, "runs": 1, "spent_usd": 0.0},
                          sets=("all",))
    assert "có/không trá hình" in md and "focus" in md and "mỏng" in md
    row = next(ln for ln in md.splitlines() if ln.startswith("| model ghi focus"))
    assert "2/3" in row and row.count("| -") == 1      # v8 only (the v7 column is empty)


def test_format_metrics_clean_set_section():
    rows = [_row("v7", shared=True), _row("v8", shared=True), _row("v8", shared=False)]
    md = M.format_metrics(rows, meta={"points": 2, "runs": 1, "spent_usd": 0.0, "set_note": "LUẬT BỘ SẠCH"},
                          sets=("clean",))
    assert "## Bộ sạch" in md and "LUẬT BỘ SẠCH" in md and "chung kịch bản" in md and "người thật" not in md


def test_verbatim_frame_needs_examples_in_the_rows_own_version():
    from evaluation.followup_replay import classify as C
    assert C.prompt_examples("v7") == [] and C.prompt_examples("v9") == [] and len(C.prompt_examples("v8")) == 7
    q = "Vì sao bạn dùng Zorbex cho việc này?"
    assert M.derive_fields(_point([]), "dig", q, version="v8")["verbatim"] is True
    assert M.derive_fields(_point([]), "dig", q, version="v9")["verbatim"] is None
    assert M.logged_rows([_point([])])[0]["verbatim"] is None  # the live reply is v7: no examples
    rows = [_row("v7", verbatim=None), _row("v9", verbatim=None, kind="steps", focus="Zorbex", focus_found=1,
                                                   focus_words=1)]
    assert M.summarize(rows)["verbatim_share"] is None
    md = M.format_metrics(rows, meta={"points": 1, "runs": 1, "spent_usd": 0.0}, sets=("all",), versions=("v7", "v9"))
    assert "v7 so với v9" in md and "v9 chạy lại" in md
    row = next(ln for ln in md.splitlines() if ln.startswith("| nguyên văn"))
    assert row.endswith("| - | - |")
    focus = next(ln for ln in md.splitlines() if ln.startswith("| model ghi focus"))
    assert focus.endswith("| - | 1/1 (100%) |")  # v9 carries a focus, v7 does not
    assert "dòng kiểu hỏi tiếp ở v9" in md
