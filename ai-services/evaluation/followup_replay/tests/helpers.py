"""Synthetic Q&A contexts and log lines in the real layout. All words are made up (no candidate text)."""
import json

from app.agents.interview_core.agent import TAIL

MAIN = "Bạn đã xây dựng bộ tìm kiếm Zorbex như thế nào?"


def make_context(*, k=2, main=MAIN, turns=(), cv="Làm bộ tìm kiếm Zorbex cho công ty Alpha.", kinds_line=None,
                 limit=2):
    """A Q&A context like ``context._qa``; ``turns`` is a list of ("agent"|"cand"|"fu1", text)."""
    head = [
        "- **Vị trí:** Kỹ sư AI. JD: Python, Quibble.",
        f"- **CV:** {cv}",
        f'- **Kế hoạch:** ✓ K1 Python · ▶ **K{k} Quibble** — câu chính: "{main}" · ○ K{k + 1} Docker.',
        f"- **Trạng thái:** hỏi tiếp K{k}: 0/{limit} · còn 8'30\".",
    ]
    if kinds_line:
        head.append(kinds_line)
    labels = {"agent": "**Agent:**", "cand": "**ƯV:**", "fu1": "**Agent (hỏi tiếp 1):**", "fu2": "**Agent (hỏi tiếp 2):**"}
    lines = [f"{n}. {labels[who]} {text}" for n, (who, text) in enumerate(turns, 1)]
    return "\n".join(head) + "\n\n**Lượt thoại**\n" + "\n".join(lines) + "\n"


def default_turns(main=MAIN, answer="Tụi mình dùng Zorbex với chỉ mục Quibble cho cả kho tài liệu."):
    return [("agent", main), ("cand", answer)]


def log_line(*, iid, ts, context, move="dig", question="Bạn dựa vào đâu để chọn Zorbex?", kind=None, call_id=None,
             extra_messages=0, agent="interview", result_type="Turn", base_url="https://api.example.org/v1"):
    """One llm-calls.jsonl line (compact JSON, agent near the start like the real file)."""
    msgs = [{"role": "system", "content": "SYSTEM"}, {"role": "user", "content": context + TAIL}]
    for i in range(extra_messages):
        msgs.append({"role": "assistant" if i % 2 == 0 else "user", "content": "x"})
    reply = {"move": move, "question": question}
    if kind:
        reply["kind"] = kind
    d = {"ts": ts, "interview_id": iid, "agent": agent, "base_url": base_url, "model": "gen-m",
         "result_type": result_type, "ok": True, "call_id": call_id or f"c{ts}",
         "request_messages": msgs, "response_text": json.dumps(reply, ensure_ascii=False)}
    return json.dumps(d, ensure_ascii=False, separators=(",", ":"))
