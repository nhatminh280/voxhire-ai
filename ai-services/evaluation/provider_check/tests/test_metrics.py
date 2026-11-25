from evaluation.provider_check import metrics as M


def row(arm, *, provider="Friendli", ttft=1.0, total=2.0, move="dig", question="Bạn làm gì tiếp theo ở đó?", error="",
        guard_called=True, guard_ok=True, guard_reasons=(), guard_error="", guard_provider="Friendli", guard_total=0.5,
        cost=0.001):
    return {"point_id": "p", "arm": arm, "run": 1, "human": True, "move": move, "question": question, "error": error,
            "provider": provider, "ttft_s": ttft, "total_s": total, "cost_usd": cost, "guard_called": guard_called,
            "guard_ok": guard_ok, "guard_reasons": list(guard_reasons), "guard_error": guard_error,
            "guard_provider": guard_provider, "guard_total_s": guard_total}


def test_percentiles_use_nearest_rank():
    assert M.percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.9) == 9
    assert M.percentile([5.0], 0.9) == 5.0
    assert M.percentile([], 0.9) is None


def test_summary_of_one_arm():
    rows = [row("pinned", ttft=t, total=t + 1, provider=p) for t, p in
            [(1.0, "Friendli"), (2.0, "Friendli"), (3.0, "CoreWeave"), (10.0, "Friendli")]]
    rows.append(row("pinned", error="LlmTimeout", ttft=None, total=4.0, provider="Friendli", guard_called=False))
    rows.append(row("pinned", error="LlmTransportError", ttft=None, total=0.2, provider=None, guard_called=False))
    s = M.summarize([*rows, row("default", ttft=99.0)], "pinned")
    assert s["outputs"] == 6 and s["errors"] == {"LlmTimeout": 1, "LlmTransportError": 1} and s["timeouts"] == 1
    assert s["providers"] == {"Friendli": 4, "CoreWeave": 1, "(không rõ)": 1}
    assert s["ttft"] == {"median": 2.5, "p90": 10.0, "max": 10.0, "n": 4}
    assert s["total"]["max"] == 11.0 and s["total"]["n"] == 4  # only calls that answered


def test_summary_guard_moves_words_and_template():
    rows = [
        row("default", move="dig", question="Bạn dựa vào đâu để chọn nó?"),                      # template, 7 words
        row("default", move="clarify", question="Bạn hãy kể ví dụ cụ thể."),                     # not template, 7 words
        row("default", move="next", question="Ta sang câu tiếp nhé.", guard_called=False),
        row("default", move="dig", question="Tại sao bạn lại chọn cách này chứ?", guard_ok=False,
            guard_reasons=["llm:F3", "llm:F5"]),
        row("default", move="dig", question="Bạn?", guard_ok=False, guard_reasons=["hard:long"]),
        row("default", move="dig", question="Một hai ba.", guard_error="LlmTimeout"),
    ]
    s = M.summarize(rows, "default")
    assert s["moves"] == {"dig": 4, "clarify": 1, "next": 1}
    assert s["guard_blocked"] == (1, 4) and s["hard_blocked"] == (1, 5)
    assert s["f_types"] == {"F3": 1, "F5": 1} and s["hard_rules"] == {"hard:long": 1}
    assert s["guard_errors"] == 1
    assert s["follow"] == 5  # dig + clarify
    assert s["template_share"] == 2 / 5
    assert s["words_median"] == 7
    assert s["guard_providers"] == {"Friendli": 4}


def test_empty_arm_does_not_crash():
    s = M.summarize([], "pinned")
    assert s["outputs"] == 0 and s["ttft"]["median"] is None and s["template_share"] is None


def test_format_has_both_arms_and_numbers_only():
    rows = [row("default", provider="Parasail"), row("pinned", provider="Friendli", question="TEXT-OF-CANDIDATE")]
    text = M.format_metrics(rows, {"points": 1, "runs": 1, "spent_usd": 0.002, "stopped": False})
    assert "default" in text and "pinned" in text and "Parasail 1" in text and "Friendli 1" in text
    assert "TEXT-OF-CANDIDATE" not in text
    assert "KHÔNG CÓ" not in text  # providers were seen: no alarm


def test_format_raises_the_alarm_when_the_pinned_arm_has_no_provider_at_all():
    rows = [row("default", provider="Parasail"), row("pinned", provider=None, guard_provider=None)]
    text = M.format_metrics(rows, {"points": 1, "runs": 1, "spent_usd": 0.0, "stopped": False})
    first = text.splitlines()[0:4]
    assert any("KHÔNG CÓ" in line for line in first)


def test_format_marks_a_budget_stop():
    text = M.format_metrics([row("default")], {"points": 1, "runs": 1, "spent_usd": 0.1, "stopped": True})
    assert "DỪNG" in text


def test_hard_rule_blocks_are_counted_apart_from_guard_llm_blocks():
    rows = [
        row("pinned"),                                                          # llm ok
        row("pinned", guard_ok=False, guard_reasons=["llm:F3"]),                # llm block
        row("pinned", guard_called=False, guard_ok=False, guard_reasons=["too_long"], guard_provider=None,
            guard_total=None),                                                  # hard block, no llm call
        row("pinned", guard_called=True, guard_ok=False, guard_reasons=["not_one_question"], guard_provider=None,
            guard_total=None),                                                  # old row shape: called=True but hard
        row("pinned", move="next", guard_called=False),                         # no guard at all
    ]
    s = M.summarize(rows, "pinned")
    assert s["guard_blocked"] == (1, 2)          # llm blocks / llm calls
    assert s["hard_blocked"] == (2, 4)           # hard blocks / outputs the guard looked at
    assert s["guard_providers"] == {"Friendli": 2}   # no "(không rõ)" from hard-rule rows
    assert s["hard_rules"] == {"too_long": 1, "not_one_question": 1}


def test_bare_llm_reason_is_counted_as_unknown_f():
    rows = [row("pinned", guard_ok=False, guard_reasons=["llm"]), row("pinned", guard_ok=False, guard_reasons=["llm:F2"])]
    s = M.summarize(rows, "pinned")
    assert s["f_types"] == {"F2": 1, "llm (không rõ F)": 1}
    assert s["hard_rules"] == {}


def test_latency_including_failed_calls_does_not_hide_a_stalling_arm():
    rows = [row("pinned", total=2.0, ttft=1.0) for _ in range(8)]
    rows += [row("pinned", error="LlmTimeout", ttft=None, total=20.0, guard_called=False),
             row("pinned", error="LlmTimeout", ttft=None, total=20.0, guard_called=False)]
    s = M.summarize(rows, "pinned")
    assert s["total"]["max"] == 2.0 and s["total"]["n"] == 8     # answered only, as before
    assert s["total_all"] == {"median": 2.0, "p90": 20.0, "max": 20.0, "n": 10}
    assert s["timeouts"] == 2


def test_failed_row_without_a_record_is_left_out_of_the_all_calls_spread():
    rows = [row("pinned", total=2.0), row("pinned", error="LlmConfigError", ttft=None, total=0.0, provider=None,
                                            guard_called=False)]
    assert M.summarize(rows, "pinned")["total_all"]["n"] == 1


def test_summary_can_be_cut_by_run():
    rows = [row("pinned", total=5.0), {**row("pinned", total=1.0), "run": 2}]
    assert M.summarize(rows, "pinned", run=1)["total"]["median"] == 5.0
    assert M.summarize(rows, "pinned", run=2)["total"]["median"] == 1.0
    assert M.summarize(rows, "pinned")["total"]["n"] == 2


def test_format_splits_latency_by_run_and_shows_all_calls_spread():
    rows = [row("default", total=3.0), {**row("default", total=1.0), "run": 2},
            row("pinned", total=3.0), {**row("pinned", total=1.0), "run": 2}]
    text = M.format_metrics(rows, {"points": 1, "runs": 2, "spent_usd": 0.0, "stopped": False})
    assert "lần 1" in text and "lần 2" in text and "kể cả lần lỗi" in text


def test_format_states_row_counts_per_arm_when_the_budget_stopped_the_run():
    rows = [row("default"), row("default"), row("pinned")]
    text = M.format_metrics(rows, {"points": 3, "runs": 2, "spent_usd": 0.1, "stopped": True})
    assert "default 2" in text.split("DỪNG")[1].splitlines()[0] + text  # stated
    assert any("DỪNG" in l and "default 2" in l and "pinned 1" in l for l in text.splitlines())


def test_metrics_can_be_rebuilt_from_a_results_file(tmp_path, capsys):
    import json
    rows = [row("default"), row("pinned", question="TEXT-OF-CANDIDATE")]
    (tmp_path / "results.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    (tmp_path / "calls-pinned.jsonl").write_text(json.dumps({"cost_usd": 0.25}) + "\n", encoding="utf-8")
    assert M.main([str(tmp_path)]) == 0
    text = (tmp_path / "metrics.md").read_text(encoding="utf-8")
    assert "TEXT-OF-CANDIDATE" not in text and "pinned" in text and "0.2500" in text
    assert "TEXT-OF-CANDIDATE" not in capsys.readouterr().out


def test_rebuild_refuses_a_folder_without_results(tmp_path):
    assert M.main([str(tmp_path)]) == 2
