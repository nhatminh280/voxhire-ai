"""Lớp 3 của lớp sửa lỗi ASR: LLM nhỏ đề xuất thay thế từng cụm từ ngữ cảnh; code quyết định đặt hay bỏ.

LLM chỉ trả danh sách `{original, replacement}`; `validate_fixes` giữ một đề xuất khi nó đặt được đúng một chỗ, qua luật chống
đổi nghĩa, không đụng thuật ngữ đang đúng, và thay bằng thuật ngữ của từ vựng (hoặc, khi `vi_fixes`, bằng chữ Việt). Không có
model (`asr_fix_llm_model == ""`) thì không dựng corrector. Log của client không chứa chữ (`log_content=False`).
"""
import asyncio
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, Field

from app.asr_fix import guard
from app.asr_fix.matcher import Suspect
from app.asr_fix.vocab import is_vi_syllable
from app.config import Settings
from app.contracts import AsrReplacement
from app.llm import AgentLlmSettings, LlmClient, LlmSettings, Price
from app.orchestrator.utterance import words
from app.text_vi import has_vietnamese_marks

AGENT = "asr_fix"
MAX_TOKENS = 200
EARLIER_KEPT = 2  # chỉ 2 đoạn cuối của lượt đi kèm làm ngữ cảnh
LOG_PATH = "logs/llm-calls.jsonl"


class LlmFix(BaseModel):
    """Một thay thế LLM đề xuất: cụm nghe nhầm và cụm đúng."""

    original: str = Field(..., max_length=80)
    replacement: str = Field(..., max_length=80)
    reason: str = Field("", max_length=120)


class LlmFixReply(BaseModel):
    """Câu trả lời có cấu trúc của LLM: tối đa 5 thay thế."""

    fixes: list[LlmFix] = Field(default_factory=list, max_length=5)


SYSTEM_PROMPT = (
    "Bạn sửa lỗi nhận dạng giọng nói (ASR) trong lời một ứng viên IT nói tiếng Việt trong buổi phỏng vấn. "
    "Đầu vào là JSON gồm: question (câu hỏi người phỏng vấn vừa hỏi), earlier (các đoạn ứng viên nói ngay trước), "
    "text (đoạn cần xét), suspects (các cụm trong text có thể bị nghe nhầm) và vocabulary (từ vựng: các thuật ngữ của buổi này).\n"
    "Chỉ thay những cụm bị nghe nhầm thành một thuật ngữ trong vocabulary khi ngữ cảnh cho thấy rõ ứng viên đã nói thuật ngữ đó. "
    "Quy tắc:\n"
    "- Mỗi cụm thay thế tối đa 3 chữ mỗi bên; original phải là chữ có nguyên văn trong text.\n"
    "- Không bao giờ đụng vào từ phủ định (không, chưa, chẳng, chả, đâu, đừng...) và không đổi số.\n"
    "- Ưu tiên thuật ngữ có trong vocabulary; không bịa thuật ngữ ngoài vocabulary.\n"
    "- Nếu ứng viên nói đúng một công nghệ khác (kể cả khi sai kiến thức) thì giữ nguyên.\n"
    "- Không chắc thì không sửa. Không viết lại câu, không sửa ngữ pháp, không sửa chữ đã đúng.\n"
    'Trả đúng một đối tượng JSON: {"fixes": [{"original": "...", "replacement": "...", "reason": "..."}]}, '
    'không có gì khác. Không có gì cần sửa thì trả {"fixes": []}.'
)


def build_messages(text: str, *, suspects: Sequence[Suspect], vocabulary: Sequence[str], question: str,
                   earlier: Sequence[str]) -> list[dict[str, Any]]:
    """Tin nhắn gửi LLM: system cố định + user là JSON (question, 2 đoạn cuối, text, các cụm đáng ngờ, từ vựng)."""
    body = {"question": question, "earlier": list(earlier)[-EARLIER_KEPT:], "text": text,
            "suspects": [s.span for s in suspects], "vocabulary": list(vocabulary)}
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(body, ensure_ascii=False)}]


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def _contains_term(original: str, vocabulary: Sequence[str]) -> bool:
    """`original` chứa trọn một thuật ngữ của từ vựng (chữ đang đúng thì không được thay)."""
    return any(t.strip() and re.search(rf"(?<!\w){re.escape(_nfc(t).strip())}(?!\w)", _nfc(original), re.IGNORECASE)
               for t in vocabulary)


def _is_vietnamese(phrase: str) -> bool:
    """Mọi chữ có dấu tiếng Việt hoặc là âm tiết Việt không dấu (không có chữ Latin)."""
    toks = words(phrase)
    return bool(toks) and all(has_vietnamese_marks(t) or is_vi_syllable(t) for t in toks)


def validate_fixes(text: str, fixes: Sequence[LlmFix], vocabulary: Sequence[str], *, vi_fixes: bool,
                   on_drop: Callable[[str], None] | None = None) -> list[AsrReplacement]:
    """Các thay thế giữ lại (theo thứ tự đề xuất); `on_drop(mã)` nhận mã lý do của từng đề xuất bị bỏ.

    Mã: `not_placed` (không có đúng một chỗ trong text), mã của `guard.violation` (`empty`, `same`, `too_many_words`,
    `negation`, `number`), `contains_term`, `not_vocab`, `overlap`. `original` trả về là chữ như trong text.
    """
    by_key = {_nfc(t).strip().lower(): _nfc(t).strip() for t in vocabulary if t.strip()}
    kept: list[AsrReplacement] = []
    spans: list[tuple[int, int]] = []

    def drop(code: str) -> None:
        if on_drop is not None:
            on_drop(code)

    for fix in fixes:
        span = guard.locate(text, fix.original)
        if span is None:
            drop("not_placed")
            continue
        if code := guard.violation(fix.original, fix.replacement):
            drop(code)
            continue
        if _contains_term(fix.original, vocabulary):
            drop("contains_term")
            continue
        replacement = by_key.get(_nfc(fix.replacement).strip().lower())
        if replacement is None and vi_fixes and _is_vietnamese(fix.replacement):
            replacement = _nfc(fix.replacement).strip()
        if replacement is None:
            drop("not_vocab")
            continue
        if any(span[0] < b and a < span[1] for a, b in spans):
            drop("overlap")
            continue
        spans.append(span)
        kept.append(AsrReplacement(original=text[span[0]:span[1]], replacement=replacement, layer="llm"))
    return kept


class LlmCorrector:
    """Lớp 3 thoả `Corrector`: một lời gọi LLM có cấu trúc rồi `validate_fixes`. Hạn giờ do `AsrFixer` giữ.

    `proposed` / `accepted` / `dropped` (theo mã) cộng dồn trong đời corrector, cho bộ đo và log đếm.
    """

    def __init__(self, client: LlmClient, *, vi_fixes: bool = False, interview_id: str | None = None) -> None:
        self._client = client
        self._vi_fixes = vi_fixes
        self._interview_id = interview_id
        self.proposed = 0
        self.accepted = 0
        self.dropped: Counter[str] = Counter()

    async def propose(self, text: str, *, suspects: Sequence[Suspect], vocabulary: Sequence[str], question: str,
                      earlier: Sequence[str]) -> list[AsrReplacement]:
        messages = build_messages(text, suspects=suspects, vocabulary=vocabulary, question=question, earlier=earlier)
        reply = await asyncio.to_thread(self._client.call, AGENT, messages, LlmFixReply,
                                        interview_id=self._interview_id)
        self.proposed += len(reply.fixes)
        out = validate_fixes(text, reply.fixes, vocabulary, vi_fixes=self._vi_fixes, on_drop=self._count_drop)
        self.accepted += len(out)
        return out

    def _count_drop(self, code: str) -> None:
        self.dropped[code] += 1


def build_llm_client(settings: Settings, *, env: Mapping[str, str] | None = None) -> LlmClient | None:
    """Client của lớp 3, hoặc None khi `asr_fix_llm_model` rỗng (lớp 3 tắt). `env`: chỉ để test tiêm khoá giả."""
    model = settings.asr_fix_llm_model.strip()
    if not model:
        return None
    llm = LlmSettings(
        agents={AGENT: AgentLlmSettings(
            base_url=settings.asr_fix_llm_base_url, api_key_env=settings.asr_fix_llm_api_key_env, model=model,
            temperature=0.0, max_tokens=MAX_TOKENS,
            timeout_s=settings.asr_fix_llm_timeout_s + 1.0,  # AsrFixer cắt ở timeout_s; client chờ thêm để lời gọi kết thúc
            json_mode=settings.asr_fix_llm_json_mode, extra_body=dict(settings.asr_fix_llm_extra_body))},
        prices={model: Price(input_per_m=settings.asr_fix_llm_price_in_per_m,
                             output_per_m=settings.asr_fix_llm_price_out_per_m)},
        budget_usd=settings.asr_fix_llm_budget_usd, log_path=LOG_PATH, log_content=False)
    return LlmClient(llm, env=env)
