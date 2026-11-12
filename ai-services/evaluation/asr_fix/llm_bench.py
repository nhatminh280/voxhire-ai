"""Chọn model cho lớp 3 (LLM nhỏ sửa lỗi ASR theo ngữ cảnh) bằng đo; lệnh tốn tiền luôn có `--dry-run` in ước tính trước.

    python evaluation/asr_fix/llm_bench.py list                      # miễn phí: GET /models của Groq và OpenRouter
    python evaluation/asr_fix/llm_bench.py sieve --dry-run           # pha A: sàng độ trễ / JSON hỏng (tốn tiền khi bỏ --dry-run)
    python evaluation/asr_fix/llm_bench.py quality --dry-run         # pha B: chất lượng qua AsrFixer thật
    python evaluation/asr_fix/llm_bench.py quality --vi-fixes --candidates <id>   # model được chọn, bật vi_fixes
    python evaluation/asr_fix/llm_bench.py report                    # bảng, model chọn (hoặc "không model nào đạt") -> ket-qua-<ngày>-lop3.md

Chữ thô lấy từ `--source` (đầu ra STT đã trả tiền ở vòng lop1, không gọi lại STT): mặc định là chữ lớp 1 (kép + chặn câu hỏng)
`runs/lop1/guard-natural-0.8.jsonl`; chạy riêng với chữ thô `runs/source/groq-v3-plain.techtest.jsonl` được. Lớp 2 chạy trước
(AsrFixer không corrector); lớp 3 chỉ được gọi cho câu mà lớp 2 để lại cụm đáng ngờ (đúng như worker). Bộ đáng ngờ = câu có nhãn
mà sau lớp 2 còn cụm đáng ngờ hoặc thiếu thuật ngữ trong từ vựng; bộ sạch = 50 câu kit viết đúng (mọi thay đổi là dương tính giả).
Khoá đọc từ biến môi trường rồi `.env` (như run_stt.py) và không bao giờ được in. Giãn ≥ 60/`--rpm` giây giữa hai request; 429 chờ
theo Retry-After. Mọi chữ ứng viên chỉ ở bộ nhớ và `runs/` (git bỏ qua); log lời gọi không có chữ.
"""
import argparse
import asyncio
import dataclasses
import datetime
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

import apply_fix
import cost
import stt_call
from labels import split_of
from manifests import AI_SERVICES, ASR_FIX_DIR, STT_DIR, load_kit, techtest_rows, vocab_for, kit_text_rows
from metrics import compact, percentile, term_counts, violations
from score_fix import aggregate

if str(AI_SERVICES) not in sys.path:  # chạy `python evaluation/asr_fix/llm_bench.py` từ thư mục khác vẫn import được app/
    sys.path.insert(0, str(AI_SERVICES))

from app.asr_fix import guard  # noqa: E402
from app.asr_fix.fixer import LLM_MIN_WORDS, AsrFixer  # noqa: E402
from app.asr_fix.llm_fix import AGENT, MAX_TOKENS, LlmCorrector, LlmFixReply, build_messages, validate_fixes  # noqa: E402
from app.asr_fix.matcher import Suspect, Vocabulary, match  # noqa: E402
from app.llm import (AgentLlmSettings, Budget, LlmClient, LlmError, LlmOutputError, LlmSettings, LlmTimeout, Price,  # noqa: E402
                     estimate_input_tokens)
from app.orchestrator.utterance import words  # noqa: E402

KIT_DIR = ASR_FIX_DIR / "kit"
RUNS_DIR = ASR_FIX_DIR / "runs"
DOC_DIR = ASR_FIX_DIR.parents[1] / "__document__" / "asr-sua-loi"
DEFAULT_SOURCE = RUNS_DIR / "lop1" / "guard-natural-0.8.jsonl"
GROQ_BASE = "https://api.groq.com/openai/v1"
OPENROUTER_BASE = "https://openrouter.ai/api/v1"
GROQ_KEY_ENV = "STT_VI_API_KEY"
OPENROUTER_KEY_ENV = "OPENROUTER_API_KEY"

LLM_TIMEOUT_S = 0.8  # hạn của lớp 3 trong worker (asr_fix_llm_timeout_s)
CLIENT_TIMEOUT_S = LLM_TIMEOUT_S + 1.0
P95_MAX_S = 0.8
BROKEN_MAX = 0.10  # tỉ lệ JSON hỏng (và lỗi lời gọi) tối đa ở pha A
MIN_GAIN_POINTS = 3.0  # độ đúng thuật ngữ (trong từ vựng) lớp 2 + 3 so với lớp 2, điểm phần trăm
TIE_POINTS = 1.0
VI_FIXES_MIN_WER_DROP = 0.5  # điểm phần trăm
SUSPECT_MAX = 120
PHASE_A_MAX_ROWS = 60  # (Claude chọn) pha A dùng mọi câu tune gọi LLM (tối đa chừng này), không chỉ 20: p95 vững hơn và cho số đo bộ kích hoạt
MAX_429 = 6
OUT_TOKENS_EST = 200
MAX_GROQ, MAX_OPENROUTER = 5, 4
OR_MAX_IN, OR_MAX_OUT, OR_MIN_CTX = 0.30, 1.00, 8192
GROQ_SKIP = ("whisper", "guard", "tts", "orpheus", "compound")

# Giá Groq (USD / 1M token vào, ra). gpt-oss và qwen đọc ngày GROQ_PRICES_CHECKED trên console.groq.com/docs/models; hai model
# llama trang đó ghi "Contact Sales" nên giữ giá niêm yết đã biết làm TRẦN (chưa kiểm lại ngày chạy). Model ngoài bảng bị bỏ.
GROQ_PRICES_CHECKED = "2026-11-12"
GROQ_PRICES: dict[str, tuple[float, float]] = {
    "llama-3.1-8b-instant": (0.05, 0.08),
    "openai/gpt-oss-20b": (0.075, 0.30),
    "openai/gpt-oss-120b": (0.15, 0.60),
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "qwen/qwen3.8-27b": (0.80, 4.00),
}


@dataclass(frozen=True)
class Candidate:
    provider: str  # "groq" | "openrouter"
    model: str
    base_url: str
    api_key_env: str
    price_in: float  # USD / 1M token
    price_out: float
    extra_body: dict = field(default_factory=dict)
    json_mode: str = "object"


def extra_body_for(provider: str, model: str) -> dict:
    """Tham số riêng để model suy luận không nghĩ dài (độ trễ): theo họ model, không hỏi nhà cung cấp."""
    if provider == "openrouter":
        return {"reasoning": {"enabled": False}}  # như configs/llm.toml
    if "gpt-oss" in model:
        return {"reasoning_effort": "low"}
    if "qwen" in model:
        return {"reasoning_effort": "none"}
    return {}


def _groq_candidates(models: list[dict]) -> list[Candidate]:
    chat = [m for m in models if m.get("active", True) and not any(s in m["id"].lower() for s in GROQ_SKIP)
            and m["id"] in GROQ_PRICES]
    chat.sort(key=lambda m: (sum(GROQ_PRICES[m["id"]]), m["id"]))
    return [Candidate("groq", m["id"], GROQ_BASE, GROQ_KEY_ENV, *GROQ_PRICES[m["id"]], extra_body_for("groq", m["id"]))
            for m in chat[:MAX_GROQ]]


def _or_prices(m: dict) -> tuple[float, float] | None:
    try:
        p = m["pricing"]
        return float(p["prompt"]) * 1e6, float(p["completion"]) * 1e6
    except (KeyError, TypeError, ValueError):
        return None


def _openrouter_candidates(models: list[dict]) -> list[Candidate]:
    ok = []
    for m in models:
        price = _or_prices(m)
        params = set(m.get("supported_parameters") or [])
        arch = m.get("architecture") or {}
        text_only = arch.get("output_modalities", ["text"]) == ["text"] and "text" in arch.get("input_modalities", ["text"])
        # giá 0 (miễn phí, router `openrouter/...`) bị giới hạn tốc độ nên làm sai độ trễ; model không ra chữ (nhạc, ảnh) bỏ
        if (price is None or m["id"].endswith(":free") or m["id"].startswith("openrouter/") or min(price) <= 0
                or price[0] > OR_MAX_IN or price[1] > OR_MAX_OUT or not text_only
                or (m.get("context_length") or 0) < OR_MIN_CTX or not params & {"response_format", "structured_outputs"}):
            continue
        ok.append((sum(price), m["id"], price))
    ok.sort()
    return [Candidate("openrouter", mid, OPENROUTER_BASE, OPENROUTER_KEY_ENV, p[0], p[1], extra_body_for("openrouter", mid))
            for _, mid, p in ok[:MAX_OPENROUTER]]


def shortlist(models: dict) -> list[Candidate]:
    """Tối đa 9 ứng viên từ `{"groq": [...], "openrouter": [...]}` (file `runs/llm-models-<ngày>.json`): Groq ≤ 5 model chat
    có trong bảng giá, rẻ trước; OpenRouter ≤ 4 model rẻ nhất có JSON có cấu trúc, ngữ cảnh ≥ 8192, giá ≤ 0,30 / 1,00, không `:free`."""
    return _groq_candidates(models.get("groq", [])) + _openrouter_candidates(models.get("openrouter", []))


# ---------- luật chọn ----------

@dataclass
class Measured:
    """Số đo pha B của một model (độ đúng là phân số, WER là phân số, p95 tính bằng giây)."""

    model: str
    p95_s: float | None
    clean_changes: int
    violations: int
    acc_l2: float
    acc_l23: float
    wer_l2: float
    wer_l23: float
    price_in: float
    price_out: float

    @property
    def gain_points(self) -> float:
        return 100.0 * (self.acc_l23 - self.acc_l2)


def passes(m: Measured) -> bool:
    """p95 ≤ 0,8 s, bộ sạch 0 thay đổi, vi phạm 0, độ đúng thuật ngữ ≥ lớp 2 + 3 điểm."""
    return (m.p95_s is not None and m.p95_s <= P95_MAX_S and m.clean_changes == 0 and m.violations == 0
            and m.gain_points >= MIN_GAIN_POINTS - 1e-9)


def choose(results: list[Measured]) -> Measured | None:
    """Trong các model đạt: mức tăng lớn nhất; kém ≤ 1 điểm thì p95 thấp hơn, rồi rẻ hơn. Không ai đạt: None."""
    ok = [m for m in results if passes(m)]
    if not ok:
        return None
    best = max(m.gain_points for m in ok)
    near = [m for m in ok if m.gain_points >= best - TIE_POINTS - 1e-9]
    return min(near, key=lambda m: (m.p95_s, m.price_in + m.price_out))


def vi_fixes_verdict(base: Measured, vi: Measured) -> bool:
    """Chỉ đề xuất bật `vi_fixes` khi WER giảm ≥ 0,5 điểm so với cùng model không bật và vẫn đạt mọi điều kiện."""
    if base.wer_l23 != base.wer_l23 or vi.wer_l23 != vi.wer_l23:  # NaN
        return False
    return 100.0 * (base.wer_l23 - vi.wer_l23) >= VI_FIXES_MIN_WER_DROP - 1e-9 and passes(vi)


# ---------- nhịp, 429, transport ----------

class Pacer:
    """Giãn ≥ 60/rpm giây giữa hai lần bắt đầu request."""

    def __init__(self, rpm: float, *, sleep=asyncio.sleep, clock=time.monotonic) -> None:
        self.interval = 60.0 / rpm
        self._sleep, self._clock = sleep, clock
        self._last: float | None = None

    async def wait(self) -> None:
        if self._last is not None:
            delay = self._last + self.interval - self._clock()
            if delay > 0:
                await self._sleep(delay)
        self._last = self._clock()


class RateTap:
    """Hook phản hồi của httpx: nhớ Retry-After của lần 429 gần nhất (khoảng chờ tối thiểu 2 s, tối đa 120 s)."""

    def __init__(self) -> None:
        self._wait: float | None = None

    def on_response(self, response: httpx.Response) -> None:
        if response.status_code == 429:
            try:
                ra = float(response.headers.get("retry-after", ""))
            except ValueError:
                ra = 0.0
            self._wait = min(max(ra + 0.5, 2.0), 120.0)

    def take_429(self) -> float | None:
        wait, self._wait = self._wait, None
        return wait


class RecordTap:
    """Thay CallLogger: giữ bản ghi lời gọi trong bộ nhớ (đã bỏ chữ) và ghi file JSONL nếu có `path`."""

    def __init__(self, path: Path | None = None) -> None:
        self.records: list = []
        self._path = path

    def write(self, entry) -> None:
        entry = entry.model_copy(update={"request_messages": None, "response_text": None})
        self.records.append(entry)
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as f:
                f.write(entry.model_dump_json() + "\n")

    def billable(self) -> list:
        """Bản ghi của lời gọi đã tới nhà cung cấp (bỏ 429: bị từ chối, không tính tiền, không có độ trễ thật)."""
        return [r for r in self.records if "HTTP 429" not in (r.error or "")]


class _DropFields(httpx.BaseTransport):
    """Bỏ trường JSON nhà cung cấp có thể từ chối (Groq báo lỗi với trường lạ như `usage` của OpenRouter)."""

    def __init__(self, inner: httpx.BaseTransport, fields: tuple[str, ...]) -> None:
        self._inner, self._fields = inner, fields

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            body = json.loads(request.content)
        except (ValueError, httpx.RequestNotRead):
            return self._inner.handle_request(request)
        for f in self._fields:
            body.pop(f, None)
        headers = [(k, v) for k, v in request.headers.items() if k.lower() != "content-length"]
        return self._inner.handle_request(httpx.Request(request.method, request.url, headers=headers,
                                                        content=json.dumps(body).encode(), extensions=request.extensions))

    def close(self) -> None:
        self._inner.close()


def make_http_client(provider: str, net: RateTap, *, inner: httpx.BaseTransport | None = None) -> httpx.Client:
    transport = inner or httpx.HTTPTransport()
    if provider == "groq":
        transport = _DropFields(transport, ("usage",))
    return httpx.Client(transport=transport, event_hooks={"response": [net.on_response]}, timeout=30.0)


@dataclass
class Runtime:
    client: object  # LlmClient (hoặc giả có call / call_with_record)
    tap: RecordTap
    net: RateTap


def make_runtime(cand: Candidate, key: str, *, log_path: Path | None, budget_usd: float,
                 http_client: httpx.Client | None = None) -> Runtime:
    """Client cho một ứng viên: đúng cấu hình lớp 3 trong worker (temperature 0, max_tokens 200, json_mode, log không chữ)."""
    net, tap = RateTap(), RecordTap(log_path)
    settings = LlmSettings(
        agents={AGENT: AgentLlmSettings(base_url=cand.base_url, api_key_env=cand.api_key_env, model=cand.model,
                                        temperature=0.0, max_tokens=MAX_TOKENS, timeout_s=CLIENT_TIMEOUT_S,
                                        json_mode=cand.json_mode, extra_body=dict(cand.extra_body))},
        prices={cand.model: Price(input_per_m=cand.price_in, output_per_m=cand.price_out)},
        budget_usd=budget_usd, log_path=os.devnull, log_content=False)
    client = LlmClient(settings, budget=Budget(budget_usd), logger=tap,
                       http_client=http_client or make_http_client(cand.provider, net), env={cand.api_key_env: key})
    return Runtime(client=client, tap=tap, net=net)


# ---------- dữ liệu ----------

@dataclass
class Row:
    id: str
    raw: str
    ref: dict  # dòng đo (text đúng, terms, ...)
    vocab: list[str]
    key: str
    terms_used: tuple[str, ...] = ()
    suspects: tuple[Suspect, ...] = ()


@dataclass
class Sets:
    tune: list[Row]
    test: list[Row]
    clean: list[Row]
    tune_l2: list[dict]
    test_l2: list[dict]
    clean_l2: list[dict]
    info: dict


def is_triggered(rec: dict) -> bool:
    """Lớp 3 sẽ được gọi cho bản ghi lớp 2 này (đúng điều kiện của AsrFixer)."""
    return not rec.get("failed") and rec["suspects"] > 0 and len(words(rec["fixed"])) >= LLM_MIN_WORDS


def _in_vocab_terms(rec: dict, ref: dict) -> list[str]:
    have = {compact(v) for v in rec["vocab"]}
    return [t for t in ref["terms"] if compact(t) in have]


def _miss(rec: dict, ref: dict) -> tuple[int, int]:
    """(tổng, trượt) của thuật ngữ trong từ vựng ở chữ đã sửa."""
    c = term_counts(ref["text"], rec["fixed"], _in_vocab_terms(rec, ref))
    return c["total"], c["total"] - c["hit"]


def trigger_stats(recs: list[dict], refs: list[dict]) -> dict:
    """Chất lượng bộ kích hoạt (cụm đáng ngờ) của lớp 2: gọi bao nhiêu lần, bao nhiêu lần trỏ vào chỗ thật sự trượt, và trần
    độ đúng nếu lớp 3 sửa đúng mọi thuật ngữ trượt trong các câu được gọi."""
    n = trig = trig_miss = vocab_terms = hit = miss_trig = miss_other = 0
    for rec, ref in zip(recs, refs):
        total, miss = _miss(rec, ref)
        n += 1
        vocab_terms += total
        hit += total - miss
        if is_triggered(rec):
            trig += 1
            trig_miss += miss > 0
            miss_trig += miss
        else:
            miss_other += miss
    return {"n": n, "triggered": trig, "triggered_per_sentence": trig / n if n else 0.0, "triggered_with_miss": trig_miss,
            "triggered_precision": trig_miss / trig if trig else None, "vocab_terms": vocab_terms, "hit": hit,
            "miss_in_triggered": miss_trig, "miss_untriggered": miss_other,
            "acc": hit / vocab_terms if vocab_terms else None,
            "ceiling_acc": (hit + miss_trig) / vocab_terms if vocab_terms else None}


def describe_trigger(name: str, st: dict) -> str:
    prec = "n/a" if st["triggered_precision"] is None else f"{100 * st['triggered_precision']:.0f}%"
    acc = "n/a" if st["acc"] is None else f"{100 * st['acc']:.1f}%"
    ceil = "n/a" if st["ceiling_acc"] is None else f"{100 * st['ceiling_acc']:.1f}%"
    return (f"  {name}: {st['n']} câu, {st['triggered']} bị nghi gọi LLM ({st['triggered_per_sentence']:.2f} lần/câu), "
            f"{st['triggered_with_miss']} trong số đó thật sự còn thiếu thuật ngữ ({prec}); độ đúng trong từ vựng sau lớp 2 {acc}, "
            f"{st['miss_untriggered']} thuật ngữ trượt ở câu không được gọi; trần nếu sửa hết thuật ngữ trượt ở câu được gọi {ceil}")


def _rows_from(items: list[tuple[dict, str]], terms_of: dict[str, list[str]], keys: dict[str, str]) -> list[Row]:
    return [Row(ref["id"], raw, ref, terms_of[keys[ref["id"]]], keys[ref["id"]]) for ref, raw in items]


async def load_sets(source: Path, *, stt_manifest: Path, labels: Path, kit_dir: Path) -> Sets:
    """Ba bộ câu + bản ghi lớp 2 (AsrFixer không corrector) của từng câu. Tech-test: chỉ câu có nhãn và có chữ thô trong
    `source`, chia tune / test bằng labels.split_of; từ vựng mô phỏng như apply_fix; bộ sạch: 50 câu kit đúng."""
    texts, info = apply_fix.source_texts(source)
    tt_all = techtest_rows(stt_manifest, labels)
    pool = sorted({t for r in tt_all if r["labelled"] for t in r["terms"]})
    _, profiles = load_kit(kit_dir)
    terms_of: dict[str, list[str]] = {}
    keys: dict[str, str] = {}

    def register(r: dict) -> None:
        key = r.get("profile") or r["id"]
        keys[r["id"]] = key
        if key not in terms_of:
            terms_of[key] = vocab_for(r, profiles, pool)

    tt = sorted((r for r in tt_all if r["labelled"] and r["id"] in texts), key=lambda r: r["id"])
    clean_refs = kit_text_rows(kit_dir)
    for r in tt + clean_refs:
        register(r)
    tune = _rows_from([(r, texts[r["id"]]) for r in tt if split_of(r["id"]) == "tune"], terms_of, keys)
    test = _rows_from([(r, texts[r["id"]]) for r in tt if split_of(r["id"]) == "test"], terms_of, keys)
    clean = _rows_from([(r, r["text"]) for r in clean_refs], terms_of, keys)
    every = tune + test + clean
    recs = await apply_fix.fix_rows_layer2([(r.id, r.raw, r.key) for r in every], "techtest", terms_of)
    by_id = {(("kit-text:" if r in clean else "") + r.id): rec for r, rec in zip(every, recs)}  # id kit không đụng id tech-test
    vocabs: dict[str, Vocabulary] = {}
    for r in every:
        rec = by_id[("kit-text:" if r in clean else "") + r.id]
        if is_triggered(rec):
            if r.key not in vocabs:
                vocabs[r.key] = await asyncio.to_thread(Vocabulary, list(terms_of[r.key]))
            res = await asyncio.to_thread(match, r.raw, vocabs[r.key])
            r.suspects, r.terms_used = tuple(res.suspects), tuple(vocabs[r.key].terms)
    n1, n2 = len(tune), len(test)
    return Sets(tune, test, clean, recs[:n1], recs[n1:n1 + n2], recs[n1 + n2:],
                {**info, "source": Path(source).name, "n_tune": n1, "n_test": n2, "n_clean": len(clean)})


def suspect_set(rows: list[Row], recs: list[dict]) -> list[tuple[Row, dict]]:
    """Bộ đáng ngờ: câu còn cụm đáng ngờ hoặc thiếu thuật ngữ trong từ vựng sau lớp 2 (≤ SUSPECT_MAX dòng)."""
    return [(r, rec) for r, rec in zip(rows, recs) if rec["suspects"] > 0 or _miss(rec, r.ref)[1] > 0][:SUSPECT_MAX]


def row_messages(row: Row, rec: dict) -> list[dict]:
    return build_messages(rec["fixed"], suspects=row.suspects or [Suspect("x", "x", 0.7)] * max(rec["suspects"], 1),
                          vocabulary=row.terms_used or row.vocab, question="", earlier=[])


# ---------- thực hiện lời gọi ----------

async def _with_429(rt: Runtime, pacer: Pacer, sleep, attempt: Callable[[], Awaitable]):
    """Giãn nhịp rồi chạy `attempt`; nếu có 429 thì chờ Retry-After và làm lại (lời gọi 429 không tính vào số đo)."""
    out = None
    for _ in range(MAX_429 + 1):
        await pacer.wait()
        out = await attempt()
        wait = rt.net.take_429()
        if wait is None:
            return out
        print(f"  429, chờ {wait:.0f} s", flush=True)
        await sleep(wait)
    return out


@dataclass
class SieveResult:
    model: str
    provider: str
    calls: int = 0
    ok: int = 0
    broken: int = 0
    timeouts: int = 0
    errors: int = 0
    p50_s: float | None = None
    p95_s: float | None = None
    answered: int = 0  # lời gọi trả JSON dùng được
    accepted_rows: int = 0  # câu có ≥ 1 đề xuất qua luật
    helpful_rows: int = 0  # câu mà đề xuất làm tăng số thuật ngữ đúng
    cost_usd: float = 0.0
    passed: bool = False
    reason: str = ""


def _apply_accepted(text: str, reps) -> str:
    for r in reps:
        span = guard.locate(text, r.original)
        if span is not None:
            text = text[:span[0]] + r.replacement + text[span[1]:]
    return text


async def _call_once(rt: Runtime, messages: list[dict]) -> dict:
    try:
        reply, rec = await asyncio.to_thread(rt.client.call_with_record, AGENT, messages, LlmFixReply)
        return {"kind": "ok", "reply": reply, "latency": rec.total_s}
    except LlmOutputError as e:
        return {"kind": "broken", "latency": e.record.total_s if e.record else None, "msg": str(e)[:80]}
    except LlmTimeout as e:
        return {"kind": "timeout", "latency": e.record.total_s if e.record else None, "msg": "timeout"}
    except LlmError as e:
        return {"kind": "error", "latency": None, "msg": f"{type(e).__name__}: {str(e)[:100]}"}


async def run_sieve(cands: list[Candidate], rows: list[Row], recs: list[dict], *, make_runtime: Callable[[Candidate], Runtime],
                    pacer: Pacer, sleep=asyncio.sleep, on_done: Callable[[SieveResult], None] | None = None) -> list[SieveResult]:
    """Pha A: mỗi ứng viên chạy tuần tự các câu nửa tune gọi LLM (sau một lần gọi khởi động bị bỏ). Loại khi p95 > 0,8 s hoặc
    > 10 % JSON hỏng / lỗi lời gọi."""
    picked = [(r, rec) for r, rec in zip(rows, recs) if is_triggered(rec)][:PHASE_A_MAX_ROWS]
    out: list[SieveResult] = []
    for cand in cands:
        res = SieveResult(cand.model, cand.provider)
        out.append(res)
        if not picked:
            res.reason = "không có câu nào gọi LLM"
            continue
        rt = make_runtime(cand)
        warm = await _with_429(rt, pacer, sleep, lambda: _call_once(rt, row_messages(*picked[0])))
        if warm["kind"] == "error":
            res.reason = f"lỗi ngay lần gọi khởi động: {warm['msg']}"
            res.calls = 1
            res.errors = 1
            if on_done:
                on_done(res)
            continue
        lat: list[float] = []
        for row, rec in picked:
            o = await _with_429(rt, pacer, sleep, lambda: _call_once(rt, row_messages(row, rec)))
            res.calls += 1
            if o["latency"] is not None:
                lat.append(o["latency"])
            if o["kind"] == "ok":
                res.ok += 1
                res.answered += 1
                reps = validate_fixes(rec["fixed"], o["reply"].fixes, row.terms_used or row.vocab, vi_fixes=False)
                res.accepted_rows += bool(reps)
                if reps:
                    ref, new = row.ref, _apply_accepted(rec["fixed"], reps)
                    before = _miss(rec, ref)[1]
                    after = _miss({**rec, "fixed": new}, ref)[1]
                    res.helpful_rows += after < before
            elif o["kind"] == "broken":
                res.broken += 1
            elif o["kind"] == "timeout":
                res.timeouts += 1
            else:
                res.errors += 1
        res.cost_usd = sum(r.cost_usd or 0.0 for r in rt.tap.billable())
        res.p50_s = percentile(lat, 50) if lat else None
        res.p95_s = percentile(lat, 95) if lat else None
        bad = res.broken + res.errors
        reasons = []
        if res.p95_s is None or res.p95_s > P95_MAX_S:
            reasons.append("p95 không đo được" if res.p95_s is None else f"p95 {res.p95_s:.2f} s > {P95_MAX_S} s")
        if res.calls and bad / res.calls > BROKEN_MAX:
            reasons.append(f"JSON hỏng {res.broken}/{res.calls}" + (f", lỗi lời gọi {res.errors}" if res.errors else ""))
        res.reason, res.passed = "; ".join(reasons), not reasons
        if on_done:
            on_done(res)
    return out


@dataclass
class QualityOutcome:
    measured: Measured
    vi_fixes: bool
    calls: int
    timeouts: int
    errors: int
    accepted: int
    proposed: int
    dropped: dict
    cost_usd: float
    p50_s: float | None
    timeout_rate: float | None
    wer_l2_test: float
    clean_changed_by_l3: int
    test_recs: list = field(default_factory=list)
    clean_recs: list = field(default_factory=list)


async def _run_rows(rows: list[Row], l2: list[dict], set_name: str, corrector: LlmCorrector, rt: Runtime, pacer: Pacer,
                    sleep) -> list[dict]:
    fixers: dict[str, AsrFixer] = {}
    recs = []
    for row, base in zip(rows, l2):
        if row.key not in fixers:
            fixers[row.key] = AsrFixer(corrector=corrector, llm_timeout_s=LLM_TIMEOUT_S)
            await fixers[row.key].set_vocabulary(row.vocab)
        fixer = fixers[row.key]

        async def attempt(fixer=fixer, row=row):
            return await fixer.fix(row.raw)

        if is_triggered(base):
            res = await _with_429(rt, pacer, sleep, attempt)
        else:
            res = await attempt()
        reps = [{"original": r.original, "replacement": r.replacement, "layer": r.layer, "score": r.score}
                for r in res.segment.replacements]
        recs.append({"id": row.id, "raw": row.raw, "fixed": res.text, "replacements": reps, "suspects": res.suspects,
                     "added_ms": float(res.total_ms), "llm": res.llm, "llm_ms": res.llm_ms, "set": set_name,
                     "vocab": row.vocab, "failed": res.failed})
    return recs


async def run_quality(cand: Candidate, sets: Sets, *, make_runtime: Callable[[Candidate], Runtime], vi_fixes: bool,
                      pacer: Pacer, sleep=asyncio.sleep) -> QualityOutcome:
    """Pha B: một ứng viên qua AsrFixer thật (lớp 2 + LlmCorrector, hạn 0,8 s) trên cả nửa test có nhãn và bộ sạch.
    Câu không còn cụm đáng ngờ không gọi LLM nên giống hệt lớp 2."""
    rt = make_runtime(cand)
    corrector = LlmCorrector(rt.client, vi_fixes=vi_fixes)
    test_recs = await _run_rows(sets.test, sets.test_l2, "techtest", corrector, rt, pacer, sleep)
    clean_recs = await _run_rows(sets.clean, sets.clean_l2, "kit-text", corrector, rt, pacer, sleep)
    if any(r["llm"] == "timeout" for r in test_recs + clean_recs):
        await sleep(CLIENT_TIMEOUT_S + 0.5)  # lời gọi quá hạn còn chạy nốt ở luồng nền: chờ để bản ghi và tiền được tính đủ
    refs = [r.ref for r in sets.test]
    agg3 = aggregate(list(zip(test_recs, refs)))
    agg2 = aggregate(list(zip(sets.test_l2, refs)))
    viol = 0
    for rec, base, ref in list(zip(test_recs, sets.test_l2, refs)) + list(zip(clean_recs, sets.clean_l2,
                                                                              [r.ref for r in sets.clean])):
        viol += sum(violations(base["fixed"], rec["fixed"], ref=ref["text"]).values())
    clean_changes = sum(r["fixed"] != r["raw"] for r in clean_recs)
    clean_by_l3 = sum(a["fixed"] != b["fixed"] for a, b in zip(clean_recs, sets.clean_l2))
    lat = [r.total_s for r in rt.tap.billable()]
    called = [r for r in test_recs + clean_recs if r["llm"] in ("ok", "timeout", "error")]
    timeouts = sum(r["llm"] == "timeout" for r in called)
    measured = Measured(model=cand.model, p95_s=percentile(lat, 95) if lat else None, clean_changes=clean_changes,
                        violations=viol, acc_l2=agg2["term_acc_vocab"] or 0.0, acc_l23=agg3["term_acc_vocab"] or 0.0,
                        wer_l2=agg2["wer"], wer_l23=agg3["wer"], price_in=cand.price_in, price_out=cand.price_out)
    return QualityOutcome(measured, vi_fixes, len(called), timeouts, sum(r["llm"] == "error" for r in called),
                          corrector.accepted, corrector.proposed, dict(corrector.dropped),
                          sum(r.cost_usd or 0.0 for r in rt.tap.billable()), percentile(lat, 50) if lat else None,
                          timeouts / len(called) if called else None, agg2["wer"], clean_by_l3, test_recs, clean_recs)


# ---------- ước tính, sổ ----------

def _schema_tokens() -> int:
    """Token của lời nhắc schema mà json_mode "object" thêm vào mỗi lời gọi."""
    return estimate_input_tokens([{"content": json.dumps(LlmFixReply.model_json_schema(), ensure_ascii=False)}])


def estimate_usd(cand: Candidate, msgs: list[list[dict]]) -> float:
    """Σ lời gọi (token vào ước tính + 200 token ra) × giá, USD."""
    extra = _schema_tokens()
    return sum((estimate_input_tokens(m) + extra) * cand.price_in + OUT_TOKENS_EST * cand.price_out for m in msgs) / 1e6


def unique_label(kind: str, label: str, ledger: Path) -> str:
    used = {r.get("label") for r in cost.ledger_rows(ledger) if r.get("kind") == kind}
    cand, n = label, 1
    while cand in used:
        n += 1
        cand = f"{label}#{n}"
    return cand


def _key(env_name: str) -> str:
    """Khoá từ biến môi trường, không có thì từ `.env` gốc repo; không bao giờ in."""
    return os.environ.get(env_name) or stt_call.read_env((env_name,))[env_name]


# ---------- file kết quả ----------

def _read_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def latest_models_file(runs_dir: Path) -> Path | None:
    files = sorted(runs_dir.glob("llm-models-*.json"))
    return files[-1] if files else None


def cmd_list(args) -> int:
    date = args.date or datetime.date.today().isoformat()
    key = _key(GROQ_KEY_ENV)
    out: dict = {"date": date}
    r = httpx.get(f"{GROQ_BASE}/models", headers={"Authorization": f"Bearer {key}"}, timeout=30)
    if r.status_code != 200:
        raise SystemExit(f"Groq /models: HTTP {r.status_code}")
    out["groq"] = [{"id": m["id"], "active": m.get("active", True), "context_window": m.get("context_window")}
                   for m in r.json().get("data", [])]
    r = httpx.get(f"{OPENROUTER_BASE}/models", timeout=60)  # công khai, không gửi khoá
    if r.status_code != 200:
        raise SystemExit(f"OpenRouter /models: HTTP {r.status_code}")
    out["openrouter"] = [{"id": m["id"], "context_length": m.get("context_length"), "pricing": m.get("pricing"),
                          "supported_parameters": m.get("supported_parameters"),
                          "architecture": {k: (m.get("architecture") or {}).get(k) for k in ("input_modalities", "output_modalities")}}
                         for m in r.json().get("data", [])]
    path = args.runs_dir / f"llm-models-{date}.json"
    _write_json(path, out)
    print(f"{path}: {len(out['groq'])} model Groq, {len(out['openrouter'])} model OpenRouter")
    return 0


def _candidates(args) -> list[Candidate]:
    path = args.models or latest_models_file(args.runs_dir)
    if path is None or not Path(path).exists():
        raise SystemExit("Chưa có danh sách model: chạy `llm_bench.py list` trước (miễn phí).")
    cands = shortlist(json.loads(Path(path).read_text(encoding="utf-8")))
    if args.candidates:
        want = {c.strip() for c in args.candidates.split(",") if c.strip()}
        cands = [c for c in cands if c.model in want]
        if not cands:
            raise SystemExit("Không ứng viên nào khớp --candidates (xem shortlist trong file model).")
    return cands


def _print_sets(sets: Sets) -> None:
    print(f"  chữ thô: {sets.info['source']} ({', '.join(sets.info.get('stt_models', [])) or 'model STT không rõ'}); "
          f"tune {sets.info['n_tune']} câu, test {sets.info['n_test']} câu, sạch {sets.info['n_clean']} câu")
    print("bộ kích hoạt của lớp 2 (cụm đáng ngờ -> gọi lớp 3):")
    print(describe_trigger("tune", trigger_stats(sets.tune_l2, [r.ref for r in sets.tune])))
    print(describe_trigger("test", trigger_stats(sets.test_l2, [r.ref for r in sets.test])))
    n_susp = len(suspect_set(sets.test, sets.test_l2))
    print(f"  bộ bị nghi (nửa test, còn cụm đáng ngờ hoặc thiếu thuật ngữ): {n_susp} câu; bộ sạch gọi LLM "
          f"{sum(is_triggered(r) for r in sets.clean_l2)}/{len(sets.clean_l2)} câu")


def _minutes(calls: int, rpm: float) -> float:
    return calls * max(60.0 / rpm, 0.5) / 60.0


def _paths(args):
    rd = args.runs_dir / args.round
    return rd, rd / "llm-sieve.json", rd / "llm-quality.json"


def _run_key(model: str, vi: bool) -> str:
    return f"{model}|vi_fixes={vi}"


def cmd_sieve(args, sleep) -> int:
    cands = _candidates(args)
    sets = asyncio.run(load_sets(args.source, stt_manifest=args.stt_manifest, labels=args.labels, kit_dir=args.kit_dir))
    _print_sets(sets)
    picked = [(r, rec) for r, rec in zip(sets.tune, sets.tune_l2) if is_triggered(rec)][:PHASE_A_MAX_ROWS]
    rd, sieve_path, _ = _paths(args)
    saved = _read_json(sieve_path, {"results": []})
    done = {r["model"] for r in saved["results"]} if not args.redo else set()
    todo = [c for c in cands if c.model not in done]
    msgs = [row_messages(r, rec) for r, rec in picked]
    calls = len(todo) * (len(picked) + 1) if picked else 0
    est = sum(estimate_usd(c, msgs + msgs[:1]) for c in todo) if picked else 0.0
    print(f"sàng: {calls} lần gọi ({len(todo)} ứng viên × ({len(picked)} dòng + 1 khởi động), {len(cands) - len(todo)} đã có), "
          f"ước tính {est:.4f} USD, ≥ {_minutes(calls, args.rpm):.1f} phút (nhịp {args.rpm:g} request/phút, chưa kể chờ 429); "
          f"đã chi {cost.spent(args.ledger):.4f} USD, trần {cost.CAP_USD:.2f} USD")
    for c in todo:
        print(f"  {c.provider:10s} {c.model}  giá {c.price_in:g}/{c.price_out:g} USD/1M  extra_body={c.extra_body or '{}'}")
    cost.guard_budget(est, args.ledger)
    if args.dry_run or not todo or not picked:
        return 0
    results = [SieveResult(**r) for r in saved["results"] if r["model"] not in {c.model for c in todo}]
    trigger = {"tune": trigger_stats(sets.tune_l2, [r.ref for r in sets.tune]),
               "test": trigger_stats(sets.test_l2, [r.ref for r in sets.test]),
               "clean_triggered": sum(is_triggered(r) for r in sets.clean_l2), "clean_n": len(sets.clean_l2)}

    def keep(res: SieveResult) -> None:
        results.append(res)
        _write_json(sieve_path, {"source": args.source.name, "date": datetime.date.today().isoformat(), "rows": len(picked),
                                 "trigger": trigger, "results": [dataclasses.asdict(r) for r in results]})

    kept_before = len(results)
    try:
        asyncio.run(run_sieve(todo, sets.tune, sets.tune_l2, make_runtime=lambda c: make_runtime(
            c, _key(c.api_key_env), log_path=rd / "llm-calls.jsonl", budget_usd=max(est * 3, 0.05)),
            pacer=Pacer(args.rpm), sleep=sleep, on_done=keep))
    finally:  # ngắt giữa chừng vẫn ghi tiền đã chi cho các ứng viên xong
        cost.record("llm", unique_label("llm", f"{args.round}/sieve", args.ledger), est,
                    sum(r.cost_usd for r in results[kept_before:]), args.ledger)
    for r in results[kept_before:]:
        print(f"  {r.model}: {'đạt' if r.passed else 'loại'} p95={r.p95_s} gọi={r.calls} JSON hỏng={r.broken} "
              f"đề xuất qua luật={r.accepted_rows}/{r.answered} {r.reason}")
    return 0


def cmd_quality(args, sleep) -> int:
    cands = _candidates(args)
    rd, sieve_path, quality_path = _paths(args)
    if args.candidates:
        chosen = cands
    elif sieve_path.exists():
        passed = {r["model"] for r in json.loads(sieve_path.read_text(encoding="utf-8"))["results"] if r["passed"]}
        chosen = [c for c in cands if c.model in passed]
    elif args.dry_run:
        chosen = cands[:args.assume_survivors]
        print(f"  (chưa có kết quả sàng: giả định {len(chosen)} ứng viên qua sàng)")
    else:
        raise SystemExit("Chưa có kết quả sàng: chạy `sieve` trước, hoặc truyền --candidates.")
    sets = asyncio.run(load_sets(args.source, stt_manifest=args.stt_manifest, labels=args.labels, kit_dir=args.kit_dir))
    _print_sets(sets)
    saved = _read_json(quality_path, {"runs": {}})
    todo = [c for c in chosen if args.redo or _run_key(c.model, args.vi_fixes) not in saved["runs"]]
    called = [(r, rec) for r, rec in list(zip(sets.test, sets.test_l2)) + list(zip(sets.clean, sets.clean_l2)) if is_triggered(rec)]
    msgs = [row_messages(r, rec) for r, rec in called]
    calls = len(todo) * len(msgs)
    est = sum(estimate_usd(c, msgs) for c in todo)
    print(f"chất lượng: {calls} lần gọi ({len(todo)} ứng viên × {len(msgs)} câu gọi LLM trong nửa test + bộ sạch, "
          f"vi_fixes={args.vi_fixes}), ước tính {est:.4f} USD, ≥ {_minutes(calls, args.rpm):.1f} phút (nhịp {args.rpm:g} "
          f"request/phút); đã chi {cost.spent(args.ledger):.4f} USD, trần {cost.CAP_USD:.2f} USD")
    cost.guard_budget(est, args.ledger)
    if args.dry_run or not todo:
        return 0
    actual = 0.0
    try:
        for cand in todo:
            out = asyncio.run(run_quality(cand, sets, make_runtime=lambda c: make_runtime(
                c, _key(c.api_key_env), log_path=rd / "llm-calls.jsonl", budget_usd=max(est * 3, 0.05)),
                vi_fixes=args.vi_fixes, pacer=Pacer(args.rpm), sleep=sleep))
            actual += out.cost_usd
            safe = cand.model.replace("/", "_")
            for name, recs in (("test", out.test_recs), ("clean", out.clean_recs)):
                p = rd / f"llm-{safe}-{name}{'-vi' if args.vi_fixes else ''}.jsonl"
                p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")
            row = {k: v for k, v in dataclasses.asdict(out).items() if k not in ("test_recs", "clean_recs")}
            saved["runs"][_run_key(cand.model, args.vi_fixes)] = {**row, "provider": cand.provider, "base_url": cand.base_url,
                                                                  "api_key_env": cand.api_key_env, "json_mode": cand.json_mode,
                                                                  "extra_body": cand.extra_body, "source": args.source.name}
            _write_json(quality_path, saved)
            m = out.measured
            print(f"  {cand.model}: p95={m.p95_s} tăng {m.gain_points:+.1f} điểm, sạch đổi {m.clean_changes}, vi phạm {m.violations}")
    finally:
        cost.record("llm", unique_label("llm", f"{args.round}/quality{'-vi' if args.vi_fixes else ''}", args.ledger), est,
                    actual, args.ledger)
    return 0


def decide(quality: dict) -> tuple[Measured | None, bool | None, dict]:
    """(model chọn, đề xuất bật vi_fixes hay None nếu chưa đo, các số đo theo model) từ `llm-quality.json`."""
    base = {k: v for k, v in quality["runs"].items() if not v["vi_fixes"]}
    measured = {v["measured"]["model"]: Measured(**v["measured"]) for v in base.values()}
    chosen = choose(list(measured.values()))
    verdict = None
    if chosen is not None:
        vi = quality["runs"].get(_run_key(chosen.model, True))
        if vi is not None:
            verdict = vi_fixes_verdict(chosen, Measured(**vi["measured"]))
    return chosen, verdict, measured


def _env_lines(run: dict, chosen: Measured, vi: bool) -> list[str]:
    lines = [f"ASR_FIX_LLM_MODEL={chosen.model}", f"ASR_FIX_LLM_BASE_URL={run['base_url']}",
             f"ASR_FIX_LLM_API_KEY_ENV={run['api_key_env']}", f"ASR_FIX_LLM_JSON_MODE={run['json_mode']}",
             f"ASR_FIX_LLM_PRICE_IN_PER_M={chosen.price_in:g}", f"ASR_FIX_LLM_PRICE_OUT_PER_M={chosen.price_out:g}"]
    if run.get("extra_body"):
        lines.append(f"ASR_FIX_LLM_EXTRA_BODY={json.dumps(run['extra_body'])}")
    if vi:
        lines.append("ASR_FIX_VI_FIXES=true")
    return lines


def _pct(x) -> str:
    return "n/a" if x is None or x != x else f"{100 * x:.1f}%"


def cmd_report(args) -> int:
    rd, sieve_path, quality_path = _paths(args)
    today = args.date or datetime.date.today().isoformat()
    sieve = _read_json(sieve_path, {"results": []})
    quality = _read_json(quality_path, {"runs": {}})
    chosen, verdict, measured = decide(quality)
    md = [f"# Kết quả lớp 3 (LLM nhỏ sửa theo ngữ cảnh), vòng `{args.round}` ({today})", ""]
    md += [f"## Pha A: sàng độ trễ (nửa tune, {sieve.get('rows', 'n/a')} câu gọi LLM, bỏ 1 lần khởi động)", "",
           "| model | gọi | p50 s | p95 s | JSON hỏng | quá hạn | lỗi | có đề xuất qua luật / trả lời được | làm tăng thuật ngữ đúng | USD | kết quả |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in sieve["results"]:
        md.append(f"| {r['model']} | {r['calls']} | {r['p50_s'] if r['p50_s'] is None else round(r['p50_s'], 2)} | "
                  f"{r['p95_s'] if r['p95_s'] is None else round(r['p95_s'], 2)} | {r['broken']} | {r['timeouts']} | {r['errors']} | "
                  f"{r['accepted_rows']}/{r['answered']} | {r['helpful_rows']} | {r['cost_usd']:.5f} | "
                  f"{'đạt' if r['passed'] else 'loại: ' + r['reason']} |")
    md += ["", "## Pha B: chất lượng qua AsrFixer thật (nửa test có nhãn + 50 câu kit đúng)", "",
           "| model | vi_fixes | p50 / p95 s | quá hạn 0,8 s | độ đúng trong từ vựng: lớp 2 → lớp 2+3 | tăng (điểm) | WER lớp 2 → 2+3 | "
           "sạch đổi | vi phạm | đề xuất / qua luật | bị luật bỏ (mã) | USD | đạt |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for key, v in quality["runs"].items():
        m = Measured(**v["measured"])
        p50 = "n/a" if v["p50_s"] is None else f"{v['p50_s']:.2f}"
        p95 = "n/a" if m.p95_s is None else f"{m.p95_s:.2f}"
        drops = ", ".join(f"{k}={n}" for k, n in sorted(v["dropped"].items())) or "-"
        md.append(f"| {m.model} | {v['vi_fixes']} | {p50} / {p95} | {_pct(v['timeout_rate'])} | {_pct(m.acc_l2)} → {_pct(m.acc_l23)} | "
                  f"{m.gain_points:+.1f} | {_pct(m.wer_l2)} → {_pct(m.wer_l23)} | {m.clean_changes} | {m.violations} | "
                  f"{v['proposed']} / {v['accepted']} | {drops} | {v['cost_usd']:.5f} | {'có' if passes(m) else 'không'} |")
    md += ["", "## Kết luận", ""]
    if chosen is None:
        md += ["**Không model nào đạt** (p95 ≤ 0,8 s, bộ sạch 0 thay đổi, vi phạm 0, tăng ≥ 3 điểm độ đúng thuật ngữ): lớp 3 để tắt "
               "(`asr_fix_llm_model = \"\"`, mặc định)."]
    else:
        run = quality["runs"][_run_key(chosen.model, False)]
        vi_note = ("chưa đo" if verdict is None else "đề xuất bật" if verdict else "không đề xuất bật (WER không giảm đủ 0,5 điểm "
                                                                                  "hoặc vi phạm điều kiện)")
        md += [f"Model chọn: `{chosen.model}` ({run['provider']}, `{run['base_url']}`, json_mode `{run['json_mode']}`, giá "
               f"{chosen.price_in:g} / {chosen.price_out:g} USD mỗi 1M token). `vi_fixes`: {vi_note}.", "",
               "Cấu hình (mặc định vẫn tắt tới khi người dùng duyệt bật):", "", "```"]
        md += _env_lines(run, chosen, bool(verdict)) + ["```"]
    md += ["", "## Bộ kích hoạt của lớp 3 (cụm đáng ngờ của lớp 2)", ""]
    trig = sieve.get("trigger")
    if trig:
        md += [describe_trigger("tune", trig["tune"]).strip(), "", describe_trigger("test", trig["test"]).strip(), "",
               f"Bộ sạch: {trig['clean_triggered']}/{trig['clean_n']} câu đúng vẫn bị gọi LLM (cụm đáng ngờ giả).", "",
               "Cột \"đề xuất qua luật / trả lời được\" ở Pha A là tỉ lệ lời gọi cho ra sửa chữa được áp dụng."]
    else:
        md += ["Chưa có số (chưa chạy `sieve`)."]
    md += [""]
    md += ["## Lưu ý", "",
           f"- Chữ thô: `{sieve.get('source') or next(iter(quality['runs'].values()), {}).get('source', 'không rõ')}` (đầu ra STT trả tiền "
           "của vòng lop1, không gọi lại STT); lớp 2 chạy trước, lớp 3 chỉ gọi cho câu còn cụm đáng ngờ.",
           "- Cỡ bộ nhỏ (nửa test ~63 câu có nhãn, 1 người nói ở bộ kit): chênh vài điểm có thể là nhiễu; chỉ so trong cùng một vòng.",
           f"- Giá Groq đọc ngày {GROQ_PRICES_CHECKED} (hai model llama giữ giá niêm yết làm trần); giá OpenRouter đọc từ `/models` lúc chạy `list`.",
           "- Độ trễ đo từ máy dev; Task 12 xác nhận bằng log buổi thật. Mọi số do code sinh.", ""]
    out_dir = args.out_dir or DOC_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"ket-qua-{today}-lop3.md"
    path.write_text("\n".join(md), encoding="utf-8")
    print(f"{path}: " + (f"model chọn {chosen.model}" if chosen else "không model nào đạt"))
    return 0


def main(argv: list[str] | None = None, *, sleep=asyncio.sleep) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("list", "sieve", "quality", "report"))
    ap.add_argument("--round", default="lop3")
    ap.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    ap.add_argument("--models", type=Path, default=None, help="runs/llm-models-<ngày>.json (mặc định: file mới nhất)")
    ap.add_argument("--candidates", default=None, help="id model, cách nhau dấu phẩy (mặc định: toàn shortlist / ứng viên qua sàng)")
    ap.add_argument("--assume-survivors", type=int, default=4, help="quality --dry-run khi chưa sàng: số ứng viên giả định")
    ap.add_argument("--vi-fixes", action="store_true", help="quality: cho lớp 3 sửa cả chữ Việt (chỉ cho model được chọn)")
    ap.add_argument("--redo", action="store_true", help="làm lại ứng viên đã có kết quả")
    ap.add_argument("--rpm", type=float, default=30.0, help="request/phút tối đa (Groq miễn phí: 30); 429 chờ theo Retry-After")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--date", default=None)
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--runs-dir", type=Path, default=RUNS_DIR)
    ap.add_argument("--ledger", type=Path, default=cost.LEDGER)
    ap.add_argument("--kit-dir", type=Path, default=KIT_DIR)
    ap.add_argument("--stt-manifest", type=Path, default=STT_DIR / "manifest.techtest.jsonl")
    ap.add_argument("--labels", type=Path, default=ASR_FIX_DIR / "data" / "techtest-terms.jsonl")
    args = ap.parse_args(argv)
    if args.rpm <= 0:
        ap.error("--rpm phải > 0")
    if args.cmd == "list":
        return cmd_list(args)
    if args.cmd == "report":
        return cmd_report(args)
    if args.cmd == "sieve":
        return cmd_sieve(args, sleep)
    return cmd_quality(args, sleep)


if __name__ == "__main__":
    raise SystemExit(main())
