"""llm_bench.py: chọn model cho lớp 3. Mọi lời gọi LLM/HTTP trong test đều là giả; dry-run không chi, không đọc khoá."""
import json
import re

import httpx
import pytest

import cost
import llm_bench
import stt_call
from labels import split_of
from llm_bench import Candidate, Measured
from test.orchestrator.llm_fakes import fake_http, sse_chunks, sse_response


# ---------- shortlist ----------

def _groq(mid, active=True):
    return {"id": mid, "active": active, "context_window": 131072, "owned_by": "x"}


def _or(mid, p_in, p_out, ctx=32768, params=("response_format", "temperature")):
    return {"id": mid, "context_length": ctx, "pricing": {"prompt": str(p_in / 1e6), "completion": str(p_out / 1e6)},
            "supported_parameters": list(params)}


def test_shortlist_rule():
    groq = [_groq("whisper-large-v3"), _groq("llama-guard-4-12b"), _groq("playai-tts"), _groq("canopylabs/orpheus-v1"),
            _groq("groq/compound"), _groq("llama-3.1-8b-instant"), _groq("openai/gpt-oss-20b"), _groq("openai/gpt-oss-120b"),
            _groq("llama-3.3-70b-versatile"), _groq("qwen/qwen3.8-27b"), _groq("unknown/not-in-price-table"),
            _groq("llama-4-scout", active=False)]
    openrouter = [_or("a/cheap-1", 0.05, 0.10), _or("a/cheap-2", 0.06, 0.12), _or("a/cheap-3", 0.07, 0.14),
                  _or("a/cheap-4", 0.08, 0.16), _or("a/cheap-5", 0.09, 0.18), _or("a/free:free", 0.0, 0.0),
                  _or("a/dear-in", 0.40, 0.50), _or("a/dear-out", 0.10, 1.50), _or("a/small-ctx", 0.01, 0.01, ctx=4096),
                  _or("a/no-json", 0.01, 0.01, params=("temperature",)), _or("a/structured", 0.02, 0.05, params=("structured_outputs",)),
                  _or("a/negative-router", -1, -1), _or("a/zero-price", 0.0, 0.0), _or("openrouter/free", 0.01, 0.01),
                  {**_or("a/music", 0.01, 0.01), "architecture": {"input_modalities": ["text"], "output_modalities": ["audio"]}},
                  {**_or("a/chat", 0.5, 0.5), "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]}}]
    out = llm_bench.shortlist({"groq": groq, "openrouter": openrouter})
    g = [c for c in out if c.provider == "groq"]
    o = [c for c in out if c.provider == "openrouter"]
    assert len(g) <= 5 and len(o) <= 4 and len(out) <= 9
    assert [c.model for c in g] == ["llama-3.1-8b-instant", "openai/gpt-oss-20b", "openai/gpt-oss-120b",
                                    "llama-3.3-70b-versatile", "qwen/qwen3.8-27b"]  # rẻ trước; không whisper/guard/tts/orpheus/compound/lạ/tắt
    assert [c.model for c in o] == ["a/structured", "a/cheap-1", "a/cheap-2", "a/cheap-3"]  # 4 rẻ nhất; không :free/đắt/ngữ cảnh nhỏ/thiếu JSON
    assert g[0].base_url == "https://api.groq.com/openai/v1" and g[0].api_key_env == "STT_VI_API_KEY"
    assert (o[0].price_in, o[0].price_out) == (pytest.approx(0.02), pytest.approx(0.05)) and o[0].api_key_env == "OPENROUTER_API_KEY"
    assert (g[0].price_in, g[0].price_out) == llm_bench.GROQ_PRICES["llama-3.1-8b-instant"]


def test_candidate_extra_body_follows_the_model_family():
    assert llm_bench.extra_body_for("groq", "openai/gpt-oss-20b") == {"reasoning_effort": "low"}
    assert llm_bench.extra_body_for("groq", "qwen/qwen3.8-27b") == {"reasoning_effort": "none"}
    assert llm_bench.extra_body_for("groq", "llama-3.1-8b-instant") == {}
    assert llm_bench.extra_body_for("openrouter", "a/b") == {"reasoning": {"enabled": False}}


# ---------- decision rule ----------

def _m(model, *, p95=0.5, clean=0, viol=0, l2=0.70, l23=0.76, wer2=0.30, wer23=0.29, price=(0.1, 0.1)):
    return Measured(model=model, p95_s=p95, clean_changes=clean, violations=viol, acc_l2=l2, acc_l23=l23,
                    wer_l2=wer2, wer_l23=wer23, price_in=price[0], price_out=price[1])


def test_decision_rule():
    table = [_m("slow", p95=0.9, l23=0.90), _m("breaks-clean", clean=1, l23=0.90), _m("violates", viol=1, l23=0.90),
             _m("small-gain", l23=0.72), _m("a", l23=0.78, p95=0.6), _m("b", l23=0.775, p95=0.4),
             _m("c", l23=0.775, p95=0.4, price=(0.05, 0.05)), _m("far-behind", l23=0.74, p95=0.1)]
    # đạt: a, b, c, far-behind (tăng ≥ 3 điểm); a tăng nhiều nhất 8, b và c kém ≤ 1 điểm -> p95 thấp hơn (b, c), rồi rẻ hơn (c)
    assert llm_bench.choose(table).model == "c"
    assert llm_bench.choose([_m("x", l23=0.70 + 0.0299)]) is None  # thiếu 3 điểm
    assert llm_bench.choose([_m("slow", p95=0.9), _m("viol", viol=2)]) is None
    assert llm_bench.choose([]) is None
    assert llm_bench.choose([_m("nodata", p95=None)]) is None


def test_gain_exactly_three_points_passes():
    assert llm_bench.passes(_m("edge", l2=0.70, l23=0.73))
    assert not llm_bench.passes(_m("edge", l2=0.70, l23=0.7299))


def test_vi_fixes_only_when_wer_drops_half_a_point_and_rules_still_hold():
    base = _m("m", wer2=0.30, wer23=0.300)
    assert llm_bench.vi_fixes_verdict(base, _m("m", wer23=0.294))  # -0,6 điểm
    assert not llm_bench.vi_fixes_verdict(base, _m("m", wer23=0.2970))  # -0,3 điểm
    assert not llm_bench.vi_fixes_verdict(base, _m("m", wer23=0.290, viol=1))
    assert not llm_bench.vi_fixes_verdict(base, _m("m", wer23=0.290, clean=1))


# ---------- pacing, 429, transport ----------

class Clock:
    def __init__(self):
        self.now, self.sleeps = 100.0, []

    async def sleep(self, s):
        self.sleeps.append(s)
        self.now += s

    def __call__(self):
        return self.now


async def test_pacer_spaces_requests():
    clk = Clock()
    pacer = llm_bench.Pacer(30, sleep=clk.sleep, clock=clk)  # 2 s giữa hai request
    await pacer.wait()
    clk.now += 0.5  # lời gọi chạy 0,5 s
    await pacer.wait()
    assert clk.sleeps == [pytest.approx(1.5)]


def test_rate_tap_records_retry_after_from_a_429():
    tap = llm_bench.RateTap()
    tap.on_response(httpx.Response(200))
    assert tap.take_429() is None
    tap.on_response(httpx.Response(429, headers={"retry-after": "7"}))
    assert tap.take_429() == pytest.approx(7.5) and tap.take_429() is None
    tap.on_response(httpx.Response(429))
    assert tap.take_429() >= 2.0  # không có Retry-After: lùi tối thiểu 2 s


def test_http_client_reports_429_to_the_tap():
    tap = llm_bench.RateTap()
    client = llm_bench.make_http_client(tap, inner=httpx.MockTransport(lambda r: httpx.Response(429, headers={"retry-after": "3"})))
    client.post("https://x.example/v1/chat/completions", json={})
    assert tap.take_429() == pytest.approx(3.5)


# ---------- sets and trigger quality ----------

def _write_sets(tmp_path, n_per_half=3):
    """Tech-test giả có nhãn: câu `pandas` bị nghe thành `bàn đồ` (lớp 2 chỉ nghi), chia đủ tune / test."""
    ids = {"tune": [], "test": []}
    i = 0
    while min(len(v) for v in ids.values()) < n_per_half:
        rid = f"techtest-{100000 + i}"
        half = split_of(rid)
        if len(ids[half]) < n_per_half:
            ids[half].append(rid)
        i += 1
    rows = [{"id": rid, "text": f"em xử lý bằng pandas trước {rid[-1]}", "duration_s": 3.0}
            for rid in ids["tune"] + ids["test"]]
    manifest, labels, source = tmp_path / "m.jsonl", tmp_path / "l.jsonl", tmp_path / "src.jsonl"
    manifest.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    labels.write_text("".join(json.dumps({"id": r["id"], "terms": ["pandas"], "checked": True}) + "\n" for r in rows),
                      encoding="utf-8")
    source.write_text("".join(json.dumps({"id": r["id"], "text": r["text"].replace("pandas", "bàn đồ"),
                                          "model": "whisper-large-v3", "run_date": "2026-11-11"}) + "\n" for r in rows),
                      encoding="utf-8")
    return {"manifest": manifest, "labels": labels, "source": source, "ids": ids}


def _common(tmp_path, s, *extra):
    return ["--round", "r3", "--source", str(s["source"]), "--stt-manifest", str(s["manifest"]), "--labels", str(s["labels"]),
            "--runs-dir", str(tmp_path / "runs"), "--ledger", str(tmp_path / "ledger.jsonl"),
            "--models", str(tmp_path / "models.json"), *extra]


def _models_file(tmp_path):
    (tmp_path / "models.json").write_text(json.dumps({"date": "2026-11-12", "groq": [_groq("llama-3.1-8b-instant"),
                                                                                    _groq("openai/gpt-oss-20b")],
                                                      "openrouter": []}), encoding="utf-8")


async def test_load_sets_and_trigger_stats(tmp_path):
    s = _write_sets(tmp_path)
    sets = await llm_bench.load_sets(s["source"], stt_manifest=s["manifest"], labels=s["labels"], kit_dir=llm_bench.KIT_DIR)
    assert [r.id for r in sets.tune] == sorted(s["ids"]["tune"]) and [r.id for r in sets.test] == sorted(s["ids"]["test"])
    assert len(sets.clean) == 50 and all(r.raw == r.ref["text"] for r in sets.clean)
    st = llm_bench.trigger_stats(sets.tune_l2, [r.ref for r in sets.tune])
    assert st["n"] == 3 and st["triggered"] == 3 and st["triggered_per_sentence"] == 1.0
    assert st["vocab_terms"] == 3 and st["hit"] == 0 and st["miss_in_triggered"] == 3 and st["ceiling_acc"] == 1.0
    assert st["triggered_with_miss"] == 3


# ---------- end to end with a fake LLM ----------

class FakeClient:
    """Thay LlmClient trong sàng pha A: mỗi lời gọi lấy một phần tử của `script` = (độ trễ, loại)."""

    def __init__(self, script, answer='{"fixes":[{"original":"bàn đồ","replacement":"pandas"}]}'):
        self.script, self.answer, self.calls = list(script), answer, 0

    def call_with_record(self, agent, messages, result_type, *, interview_id=None):
        from app.contracts import LlmCallLog
        from app.llm import LlmOutputError

        lat, kind = self.script[self.calls % len(self.script)]
        self.calls += 1
        rec = LlmCallLog(ts=0, interview_id=None, agent=agent, base_url="b", model="m", result_type="LlmFixReply", ttft_s=None,
                         total_s=lat, input_tokens=100, output_tokens=10, cost_usd=0.00001, cost_source="provider",
                         ok=kind == "ok", error_type=None, error=None, request_messages=None, response_text=None)
        if kind == "broken":
            err = LlmOutputError("bad")
            err.record = rec
            raise err
        return result_type.model_validate_json(self.answer), rec


def _runtime(client):
    return llm_bench.Runtime(client=client, tap=llm_bench.RecordTap(), net=llm_bench.RateTap())


async def test_sieve_rejects_slow_and_broken_candidates(tmp_path):
    s = _write_sets(tmp_path, 4)
    sets = await llm_bench.load_sets(s["source"], stt_manifest=s["manifest"], labels=s["labels"], kit_dir=llm_bench.KIT_DIR)
    cands = [Candidate("groq", "fast", "u", "K", 0.1, 0.1), Candidate("groq", "slow", "u", "K", 0.1, 0.1),
             Candidate("groq", "broken", "u", "K", 0.1, 0.1)]
    clients = {"fast": FakeClient([(0.3, "ok")]), "slow": FakeClient([(0.3, "ok"), (0.3, "ok"), (0.95, "ok")]),
               "broken": FakeClient([(0.3, "ok"), (0.3, "broken")])}
    clk = Clock()
    res = await llm_bench.run_sieve(cands, sets.tune, sets.tune_l2, make_runtime=lambda c: _runtime(clients[c.model]),
                                    pacer=llm_bench.Pacer(600, sleep=clk.sleep, clock=clk), sleep=clk.sleep)
    by = {r.model: r for r in res}
    assert by["fast"].passed and by["fast"].calls == 4 and by["fast"].accepted_rows == 4 and by["fast"].p95_s == pytest.approx(0.3)
    assert clients["fast"].calls == 5  # +1 lần gọi khởi động bị bỏ
    assert not by["slow"].passed and "p95" in by["slow"].reason
    assert not by["broken"].passed and by["broken"].broken == 2 and "JSON" in by["broken"].reason


async def test_quality_run_through_the_real_fixer_with_a_fake_http_model(tmp_path):
    s = _write_sets(tmp_path, 3)
    sets = await llm_bench.load_sets(s["source"], stt_manifest=s["manifest"], labels=s["labels"], kit_dir=llm_bench.KIT_DIR)
    cand = Candidate("groq", "m", "https://x.example/v1", "K", 0.1, 0.2)

    def handler(request):  # chỉ sửa câu giả của test; câu kit thật thì trả không sửa gì
        body = json.dumps(json.loads(request.content)["messages"], ensure_ascii=False)
        answer = '{"fixes":[{"original":"bàn đồ","replacement":"pandas"}]}' if "bàn đồ trước" in body else '{"fixes":[]}'
        return sse_response(sse_chunks([answer], usage={"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}))

    rt = llm_bench.make_runtime(cand, "key", log_path=tmp_path / "calls.jsonl", budget_usd=1.0,
                                http_client=fake_http(handler))
    clk = Clock()
    out = await llm_bench.run_quality(cand, sets, make_runtime=lambda c: rt, vi_fixes=False,
                                      pacer=llm_bench.Pacer(600, sleep=clk.sleep, clock=clk), sleep=clk.sleep)
    m = out.measured
    assert m.acc_l2 == 0.0 and m.acc_l23 == 1.0 and m.clean_changes == 0 and m.violations == 0
    assert m.p95_s is not None and m.price_in == 0.1
    n_calls = sum(llm_bench.is_triggered(r) for r in sets.test_l2 + sets.clean_l2)
    assert n_calls >= 3 and out.calls == n_calls and out.accepted == 3 and out.proposed == 3
    assert out.cost_usd == pytest.approx((100 * 0.1 + 10 * 0.2) / 1e6 * n_calls) and out.timeouts == 0 and out.dropped == {}


async def test_a_model_that_rewrites_clean_sentences_is_caught_by_the_clean_set(tmp_path):
    s = _write_sets(tmp_path, 3)
    sets = await llm_bench.load_sets(s["source"], stt_manifest=s["manifest"], labels=s["labels"], kit_dir=llm_bench.KIT_DIR)
    cand = Candidate("groq", "m", "https://x.example/v1", "K", 0.1, 0.2)

    def handler(request):  # luôn đề xuất cả hai: đúng ở câu giả, sai ở câu kit "bản đồ nhiệt" (từ bẫy)
        return sse_response(sse_chunks(['{"fixes":[{"original":"bàn đồ","replacement":"pandas"},'
                                        '{"original":"bản đồ","replacement":"pandas"}]}'],
                                       usage={"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}))

    rt = llm_bench.make_runtime(cand, "key", log_path=None, budget_usd=1.0, http_client=fake_http(handler))
    clk = Clock()
    out = await llm_bench.run_quality(cand, sets, make_runtime=lambda c: rt, vi_fixes=False,
                                      pacer=llm_bench.Pacer(600, sleep=clk.sleep, clock=clk), sleep=clk.sleep)
    assert out.measured.clean_changes >= 1 and out.measured.violations >= 1 and not llm_bench.passes(out.measured)


# ---------- dry run ----------

def test_bench_dry_run_spends_nothing(tmp_path, monkeypatch, capsys):
    s = _write_sets(tmp_path)
    _models_file(tmp_path)
    monkeypatch.setattr(stt_call, "read_env", lambda keys: pytest.fail("dry-run must not read keys"))
    monkeypatch.setattr(llm_bench, "make_runtime", lambda *a, **k: pytest.fail("dry-run must not build a client"))
    monkeypatch.delenv("STT_VI_API_KEY", raising=False)
    assert llm_bench.main(["sieve", "--dry-run", *_common(tmp_path, s)]) == 0
    out = capsys.readouterr().out
    m = re.search(r"sàng: (\d+) lần gọi .*?([\d.]+) USD.*?([\d.]+) phút", out)
    assert m and int(m.group(1)) == 2 * (3 + 1)  # 2 ứng viên × (3 dòng tune bị nghi + 1 khởi động)
    assert llm_bench.main(["quality", "--dry-run", "--assume-survivors", "2", *_common(tmp_path, s)]) == 0
    out = capsys.readouterr().out
    assert re.search(r"chất lượng: \d+ lần gọi .*?USD", out) and "bị nghi" in out
    assert not (tmp_path / "ledger.jsonl").exists() and not (tmp_path / "runs").exists()


def test_real_run_is_blocked_when_the_estimate_crosses_the_cap(tmp_path, monkeypatch):
    s = _write_sets(tmp_path)
    _models_file(tmp_path)
    (tmp_path / "ledger.jsonl").write_text(json.dumps({"kind": "stt", "label": "x", "estimate": 1.99999, "actual": 1.99999}) + "\n")
    monkeypatch.setattr(llm_bench, "make_runtime", lambda *a, **k: pytest.fail("must stop before any client"))
    with pytest.raises(SystemExit, match="vượt trần"):
        llm_bench.main(["sieve", *_common(tmp_path, s)])


def test_ledger_label_is_unique_per_kind(tmp_path):
    ledger = tmp_path / "l.jsonl"
    cost.record("llm", "r3/sieve", 0.1, 0.05, ledger)
    assert llm_bench.unique_label("llm", "r3/sieve", ledger) == "r3/sieve#2"
    assert llm_bench.unique_label("llm", "r3/quality", ledger) == "r3/quality"


# ---------- chạy thật (giả) qua main: sàng -> chất lượng -> báo cáo ----------

def test_full_flow_writes_results_one_ledger_row_per_spend_and_a_report(tmp_path, monkeypatch, capsys):
    s = _write_sets(tmp_path)
    _models_file(tmp_path)
    monkeypatch.setattr(llm_bench, "_key", lambda env: "k")

    def handler(request):
        body = json.dumps(json.loads(request.content)["messages"], ensure_ascii=False)
        answer = '{"fixes":[{"original":"bàn đồ","replacement":"pandas"}]}' if "bàn đồ trước" in body else '{"fixes":[]}'
        return sse_response(sse_chunks([answer], usage={"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}))

    def fake_runtime(cand, key, *, log_path, budget_usd, http_client=None):
        assert key == "k"
        return llm_bench.make_runtime.__wrapped__(cand, key, log_path=log_path, budget_usd=budget_usd,
                                                  http_client=fake_http(handler))

    real = llm_bench.make_runtime
    fake_runtime.__wrapped__ = real
    monkeypatch.setattr(llm_bench, "make_runtime", fake_runtime)
    common = _common(tmp_path, s, "--rpm", "60000")
    assert llm_bench.main(["sieve", *common]) == 0
    sieve = json.loads((tmp_path / "runs" / "r3" / "llm-sieve.json").read_text(encoding="utf-8"))
    assert [r["model"] for r in sieve["results"]] == ["llama-3.1-8b-instant", "openai/gpt-oss-20b"]
    assert all(r["passed"] and r["accepted_rows"] == 3 for r in sieve["results"]) and sieve["trigger"]["tune"]["triggered"] == 3
    rows = cost.ledger_rows(tmp_path / "ledger.jsonl")
    assert [(r["kind"], r["label"]) for r in rows] == [("llm", "r3/sieve")] and rows[0]["actual"] > 0
    assert llm_bench.main(["sieve", *common]) == 0  # đã có kết quả: không gọi lại, không ghi sổ
    assert len(cost.ledger_rows(tmp_path / "ledger.jsonl")) == 1
    assert llm_bench.main(["quality", *common]) == 0
    assert llm_bench.main(["quality", "--vi-fixes", "--candidates", "llama-3.1-8b-instant", *common]) == 0
    quality = json.loads((tmp_path / "runs" / "r3" / "llm-quality.json").read_text(encoding="utf-8"))
    assert set(quality["runs"]) == {"llama-3.1-8b-instant|vi_fixes=False", "openai/gpt-oss-20b|vi_fixes=False",
                                    "llama-3.1-8b-instant|vi_fixes=True"}
    assert [r["label"] for r in cost.ledger_rows(tmp_path / "ledger.jsonl")] == ["r3/sieve", "r3/quality", "r3/quality-vi"]
    assert (tmp_path / "runs" / "r3" / "llm-llama-3.1-8b-instant-test.jsonl").exists()
    out_dir = tmp_path / "doc"
    assert llm_bench.main(["report", "--date", "2026-11-13", "--out-dir", str(out_dir), *common]) == 0
    md = (out_dir / "ket-qua-2026-11-13-lop3.md").read_text(encoding="utf-8")
    assert re.search(r"Model chọn: `(llama-3.1-8b-instant|openai/gpt-oss-20b)`", md) and "ASR_FIX_LLM_MODEL=" in md  # hòa: p95 quyết
    assert "Pha A" in md and "Pha B" in md and "Lưu ý" in md and "bị nghi gọi LLM" in md
    assert "bàn đồ" not in md and "bản đồ" not in md  # không chữ ứng viên trong báo cáo


def test_report_says_no_model_passed(tmp_path):
    (tmp_path / "runs" / "r3").mkdir(parents=True)
    (tmp_path / "runs" / "r3" / "llm-sieve.json").write_text(json.dumps({"results": []}))
    (tmp_path / "runs" / "r3" / "llm-quality.json").write_text(json.dumps({"runs": {}}))
    assert llm_bench.main(["report", "--runs-dir", str(tmp_path / "runs"), "--round", "r3", "--out-dir", str(tmp_path / "d"),
                           "--date", "2026-11-13"]) == 0
    assert "Không model nào đạt" in (tmp_path / "d" / "ket-qua-2026-11-13-lop3.md").read_text(encoding="utf-8")


class _Boom(FakeClient):
    def call_with_record(self, *a, **k):
        super().call_with_record(*a, **k)  # warm-up works, then the process "is interrupted" mid-candidate
        if self.calls >= 3:
            raise RuntimeError("interrupted")
        return super().call_with_record(*a, **k)


def test_interrupted_sieve_leaves_a_ledger_row_that_never_under_counts(tmp_path, monkeypatch):
    s = _write_sets(tmp_path)
    _models_file(tmp_path)
    monkeypatch.setattr(llm_bench, "_key", lambda env: "k")
    monkeypatch.setattr(llm_bench, "make_runtime", lambda cand, key, **kw: _runtime(_Boom([(0.2, "ok")])))
    with pytest.raises(RuntimeError, match="interrupted"):
        llm_bench.main(["sieve", *_common(tmp_path, s), "--rpm", "60000"])
    rows = cost.ledger_rows(tmp_path / "ledger.jsonl")
    assert [r["label"] for r in rows] == ["r3/sieve"] and rows[0]["actual"] is None and rows[0]["estimate"] > 0
    assert cost.spent(tmp_path / "ledger.jsonl") == pytest.approx(rows[0]["estimate"])  # the estimate is counted


def test_interrupted_quality_leaves_a_ledger_row_that_never_under_counts(tmp_path, monkeypatch):
    s = _write_sets(tmp_path)
    _models_file(tmp_path)
    monkeypatch.setattr(llm_bench, "_key", lambda env: "k")

    async def boom(*a, **k):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(llm_bench, "run_quality", boom)
    with pytest.raises(RuntimeError):
        llm_bench.main(["quality", "--assume-survivors", "1", "--candidates", "llama-3.1-8b-instant", *_common(tmp_path, s)])
    rows = cost.ledger_rows(tmp_path / "ledger.jsonl")
    assert rows[0]["label"] == "r3/quality" and rows[0]["actual"] is None and cost.spent(tmp_path / "ledger.jsonl") > 0


def test_finished_phase_records_the_cost_of_every_runtime_built(tmp_path, monkeypatch):
    s = _write_sets(tmp_path)
    _models_file(tmp_path)
    monkeypatch.setattr(llm_bench, "_key", lambda env: "k")
    real = llm_bench.make_runtime

    def handler(request):
        return sse_response(sse_chunks(['{"fixes":[]}'], usage={"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}))

    monkeypatch.setattr(llm_bench, "make_runtime", lambda cand, key, **kw: real(cand, key, **{**kw, "http_client": fake_http(handler)}))
    assert llm_bench.main(["sieve", *_common(tmp_path, s), "--rpm", "60000"]) == 0
    (row,) = cost.ledger_rows(tmp_path / "ledger.jsonl")
    cands = llm_bench.shortlist(json.loads((tmp_path / "models.json").read_text(encoding="utf-8")))
    want = sum((3 + 1) * (100 * c.price_in + 10 * c.price_out) / 1e6 for c in cands)  # 3 rows + warm-up per candidate
    assert row["actual"] == pytest.approx(want)
