"""Replay points from the llm-calls logs: one logged Q&A follow-up decision, its exact input and its history.

Pure of the network: reads JSONL files, parses the context text the interview agent built (``context.py``) and
rebuilds what v8 would have shown (the kinds-used line). Candidate words stay in memory and in ``out/`` only.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from app.agents.interview_core.agent import TAIL
from app.agents.interview_core.context import _KINDS_SHOWN
from app.agents.interview_core.moves import FOLLOW_UP_KINDS

from evaluation.followup_replay.classify import follow_up_kind, readable

FOLLOW_MOVES = ("dig", "clarify")  # the moves that carry a kind (``moves.KIND_MOVES``)
KINDS_LABEL = "- **Kiểu hỏi tiếp đã dùng:** "

# Sessions where a person spoke to the agent (research section 2): old v1 tests, the v2 screening/AI tests and
# every "m-..." manual run. Every other id (qa-sim-*, smoke*, t-1, uuids of the scripted bot suite) is simulated.
HUMAN_PREFIXES: tuple[str, ...] = (
    "m-", "e2820ffd", "6bcd61df", "f2032b32", "2faca128", "23a08690", "c3885263", "f1d8b7a9",
    "1b60afab", "bc6aa93b", "87601e34", "a07417a6",
)

# Sessions that read one shared script (research section 2): not independent of each other, so reported apart.
SHARED_SCRIPT_PREFIXES: tuple[str, ...] = ("m-stt4", "m-stt5", "m-stt6", "m-r4c")

# The clean set: person sessions from the day the live STT got good (Groq large-v3 + whole-turn re-STT, 21/11, Vietnam
# time) and the shared-script sessions (a person reading a written script), with a readable last answer
# (``classify.readable``). Older person sessions are mostly garbled STT, so a follow-up there cannot be judged.
CLEAN_SINCE = datetime(2026, 11, 21, tzinfo=timezone(timedelta(hours=7))).timestamp()
CLEAN_RULE = ("buổi dùng chung kịch bản (m-stt4, m-stt5b, m-stt6, m-r4c) và buổi người thật từ 2026-11-21 (giờ VN), "
              "chỉ giữ điểm có câu trả lời cuối đọc được: ≥ 6 từ và ≥ 85% từ là âm tiết trong danh sách từ tiếng Việt "
              "của asr_fix hoặc từ Latin")

_MAIN = re.compile(r'▶ \*\*K(\d+)[^*]*\*\* — câu chính: "(.*?)"(?: · [✓▶○]|\.\s*$)', re.M)
_CV = re.compile(r"^- \*\*CV:\*\* (.*)$", re.M)
_TURNS_AT = "\n\n**Lượt thoại**\n"
_TURN = re.compile(r"^\d+\. \*\*((ƯV|Agent)[^*]*):\*\* ", re.M)
_ASKED = re.compile(r"hỏi tiếp K(\d+):")


@dataclass
class Turn:
    role: str  # "agent" | "cand"
    text: str
    label: str = ""  # e.g. "Agent (hỏi tiếp 1)"


@dataclass
class ParsedContext:
    main_question: str = ""
    main_number: int | None = None
    cv: str = ""
    turns: list[Turn] = field(default_factory=list)

    @property
    def last_answer(self) -> str:
        return next((t.text for t in reversed(self.turns) if t.role == "cand"), "")

    @property
    def agent_lines(self) -> list[str]:
        return [t.text for t in self.turns if t.role == "agent"]

    @property
    def said_follow_ups(self) -> list[str]:
        """Follow-ups already said under the current main question (the context labels them "hỏi tiếp")."""
        return [t.text for t in self.turns if t.role == "agent" and "hỏi tiếp" in t.label]

    @property
    def known_text(self) -> str:
        """What the candidate heard or said: every turn, the main question and the CV line."""
        return "\n".join([self.cv, self.main_question, *[t.text for t in self.turns]])


def parse_context(context: str) -> ParsedContext:
    """Main question, CV line and turns of a Q&A context text (the layout of ``context._qa``)."""
    head, _, body = context.partition(_TURNS_AT)
    main = _MAIN.search(head)
    cv = _CV.search(head)
    marks = list(_TURN.finditer(body))
    turns = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(body)
        turns.append(Turn("cand" if m.group(2) == "ƯV" else "agent", body[m.end():end].strip("\n"), m.group(1)))
    return ParsedContext(main_question=main.group(2) if main else "", main_number=int(main.group(1)) if main else None,
                         cv=cv.group(1) if cv else "", turns=turns)


def kinds_line(kinds: list[str]) -> str | None:
    """The v8 context line for the kinds already used (same text as ``context._kinds_used``)."""
    used = [k for k in kinds if k][-_KINDS_SHOWN:]
    if not used:
        return None
    return f"{KINDS_LABEL}{', '.join(used)} (gần nhất: {used[-1]})."


def insert_kinds_line(user_message: str, kinds: list[str]) -> str:
    """``user_message`` with the kinds line where ``context._qa`` puts it (after the status line); no kinds: unchanged."""
    line = kinds_line(kinds)
    if line is None:
        return user_message
    if _TURNS_AT not in user_message:
        raise ValueError("not a Q&A context: no turns section")
    head, _, rest = user_message.partition(_TURNS_AT)
    return f"{head}\n{line}{_TURNS_AT}{rest}"


def is_human(interview_id: str | None, prefixes: Iterable[str] = HUMAN_PREFIXES) -> bool:
    """True for a session a person took part in (the rule above)."""
    return bool(interview_id) and any(interview_id.startswith(p) for p in prefixes)


def is_shared_script(interview_id: str | None) -> bool:
    """True for the live sessions that all followed one shared script."""
    return bool(interview_id) and interview_id.startswith(SHARED_SCRIPT_PREFIXES)


@dataclass
class Point:
    id: str
    interview_id: str
    ts: float
    human: bool
    user_message: str           # exactly what v7 was given (context + tail)
    logged_move: str
    logged_question: str
    main_number: int | None
    earlier: list[tuple[int | None, str]]  # follow-ups of the session before this one: (main number, kind)
    parsed: ParsedContext

    @property
    def shared(self) -> bool:
        return is_shared_script(self.interview_id)

    @property
    def context(self) -> str:
        """The context text without the tail (what the guard sees)."""
        return self.user_message.removesuffix(TAIL)

    @property
    def earlier_kinds(self) -> list[str]:
        return [k for _, k in self.earlier]


@dataclass
class _Call:
    interview_id: str
    ts: float
    user: str
    n_messages: int
    move: str
    question: str
    kind: str
    system: str = ""   # the logged system prompt (``provider_check`` replays it as logged)
    agent: str = "interview"


def _calls(paths: Iterable[str | Path]) -> Iterator[_Call]:
    """Real-model interview Turn calls with their messages, once per ``call_id`` over all files."""
    seen: set[str] = set()
    for path in paths:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"agent":"interview' not in line[:400]:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("agent") not in ("interview", "interview_fallback") or d.get("result_type") != "Turn":
                    continue
                if "example.test" in (d.get("base_url") or ""):
                    continue  # test stubs
                cid = d.get("call_id")
                if cid in seen:
                    continue
                seen.add(cid)
                msgs = d.get("request_messages") or []
                user = msgs[1].get("content", "") if len(msgs) > 1 else ""
                system = msgs[0].get("content", "") if msgs else ""
                if not (user.endswith(TAIL) and _TURNS_AT in user and _ASKED.search(user)):
                    continue  # not a Q&A context
                try:
                    reply = json.loads(d.get("response_text") or "")
                except ValueError:
                    reply = {}
                if not isinstance(reply, dict):
                    continue
                yield _Call(d.get("interview_id") or "", float(d.get("ts") or 0.0), user, len(msgs),
                            str(reply.get("move") or ""), str(reply.get("question") or ""), str(reply.get("kind") or ""),
                            system, d["agent"])


def _main_of(user: str) -> int | None:
    m = _ASKED.search(user)
    return int(m.group(1)) if m else None


def build_points(paths: Iterable[str | Path], human_prefixes: Iterable[str] = HUMAN_PREFIXES) -> list[Point]:
    """Every first-draft dig/clarify decision in the logs, oldest first; identical contexts kept once.

    "Earlier" follow-ups of a session are the final replies (the regenerated one when a draft was blocked) of its
    earlier dig/clarify calls; their kind is the logged one, else the regex classifier's.
    """
    human_prefixes = tuple(human_prefixes)
    calls = sorted(_calls(paths), key=lambda c: c.ts)
    final: dict[tuple[str, str], _Call] = {}
    for c in calls:
        final[(c.interview_id, c.user)] = c  # the last call on a context is the one that was spoken
    spoken = [c for c in final.values() if c.move in FOLLOW_MOVES and c.question]
    spoken.sort(key=lambda c: c.ts)

    points: list[Point] = []
    seen_ctx: set[str] = set()
    for c in calls:
        if c.n_messages != 2 or c.move not in FOLLOW_MOVES or not c.question:
            continue
        digest = hashlib.sha1(c.user.encode("utf-8")).hexdigest()
        if digest in seen_ctx:
            continue
        seen_ctx.add(digest)
        earlier = []
        for e in spoken:
            if e.interview_id != c.interview_id or e.ts >= c.ts:
                continue
            kind = e.kind if e.kind in FOLLOW_UP_KINDS else follow_up_kind(e.question)
            if kind:
                earlier.append((_main_of(e.user), kind))
        parsed = parse_context(c.user.removesuffix(TAIL))
        points.append(Point(id=digest[:10], interview_id=c.interview_id, ts=c.ts,
                            human=is_human(c.interview_id, human_prefixes), user_message=c.user,
                            logged_move=c.move, logged_question=c.question, main_number=_main_of(c.user),
                            earlier=earlier, parsed=parsed))
    return points


def is_clean(point: Point) -> bool:
    """The point belongs to the clean set (``CLEAN_RULE``)."""
    recent = point.human and point.ts >= CLEAN_SINCE
    return (point.shared or recent) and readable(point.parsed.last_answer)
