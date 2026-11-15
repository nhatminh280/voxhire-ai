"""AI-led answer capture: read HR's questions, record answers (SOW-03, task 3.2).

Pure functions over the FSM context, called from ``fsm.transition`` when
the session is AI-led and runs from a snapshot. The AI decides nothing:
questions come from the snapshot in order, every one is asked, and an
answer closes only when the candidate says so (button, "xong") or stays
silent through the confirm prompts. No time limit, no LLM.

    question read ─▶ answer OPEN ─(5 s quiet)─▶ "are you done?" ─(8 s)─▶ move-on check ─(8 s)─▶ close
                       ▲  speech reopens  │ "xong" / Done button ─────────────────────────────▶ close
"""

from __future__ import annotations

from app.contracts import (
    AnswerEndReason,
    Effect,
    InterviewContext,
    InterviewState,
    PlayQuestion,
    QuestionCursor,
    RunEvaluation,
    SaveAnswer,
    SayLine,
)
from app.orchestrator.config import TimingRules
from app.orchestrator.session_lines import line

S = InterviewState
VOICE_KINDS = frozenset({"intro", "qa", "behavioral", "closing"})

# Short replies that close an answer (checked on the whole fragment, lowercased).
_DONE = ("xong", "xong rồi", "em xong rồi", "tôi xong rồi", "mình xong rồi", "hết rồi",
         "vậy thôi", "thế thôi", "i'm done", "i am done", "done", "that's all", "that is all")
# Only right after a prompt ("are you done?" / "anything to add?"): yes / no both mean done.
_AFTER_PROMPT = ("rồi", "dạ rồi", "rồi ạ", "yes", "yeah", "yes i'm done", "không", "dạ không",
                 "không ạ", "no", "nope", "no thanks", "nothing else")
_REPEAT = ("nhắc lại", "đọc lại", "lặp lại", "nói lại", "repeat", "say that again", "again please",
           "can you repeat")


def session_flow(c: InterviewContext) -> bool:
    """Whether this context runs the AI-led snapshot flow (else the per-part flow)."""
    snap = c.request.snapshot
    return bool(snap) and not snap.get("legacy") and c.request.mode == "ai_led"


def _norm(text: str) -> str:
    return " ".join(text.lower().replace(",", " ").replace(".", " ").replace("!", " ").split())


def reply_intent(text: str, stage: int) -> str | None:
    """``"done"`` / ``"repeat"`` for a short reply, else None (it is answer content)."""
    t = _norm(text)
    if not t or len(t.split()) > 6:
        return None
    if any(p in t for p in _REPEAT):
        return "repeat"
    if t in _DONE or (stage > 0 and t in _AFTER_PROMPT):
        return "done"
    return None


def questions_of(c: InterviewContext, phase_index: int) -> list[tuple[str, str]]:
    """(id, text) of a phase's questions from the snapshot; [] for non-voice phases."""
    phases = (c.request.snapshot or {}).get("phases") or []
    if phase_index >= len(phases):
        return []
    phase = phases[phase_index]
    if phase.get("kind") not in VOICE_KINDS:
        return []
    qset = (phase.get("resolved") or {}).get("question_set") or {}
    texts = [q.get("text") for q in qset.get("questions") or [] if q.get("text")]
    return [(f"{phase.get('id')}:{i}", t) for i, t in enumerate(texts)]


def _say(c: InterviewContext, line_id: str) -> SayLine:
    cur = c.cursor
    n = cur.prompts_said if cur else 0
    if cur:
        cur.prompts_said += 1
    return SayLine(line_id=line_id, text=line(c.request.language, line_id, n))


def _ask(c: InterviewContext, phase_index: int, q_index: int, at: float) -> list[Effect]:
    qid, text = questions_of(c, phase_index)[q_index]
    # AI-led voice phases are untimed (D11): no deadline is left running.
    c.state, c.phase_index, c.deadline = S.in_phase, phase_index, None
    c.cursor = QuestionCursor(phase_index=phase_index, question_index=q_index, question_id=qid,
                              question_text=text, t_question_start=at)
    return [PlayQuestion(question_id=qid, text=text)]


def enter_phase(c: InterviewContext, phase_index: int, at: float) -> list[Effect]:
    """Ask the first question of the first phase at or after ``phase_index`` that has any;
    finish when none is left."""
    phases = (c.request.snapshot or {}).get("phases") or []
    for i in range(phase_index, len(phases)):
        if questions_of(c, i):
            return _ask(c, i, 0, at)
    return finish(c)


def finish(c: InterviewContext) -> list[Effect]:
    c.cursor = None
    c.state, c.deadline, c.silence_due = S.evaluating, None, None
    return [SayLine(line_id="closing", text=line(c.request.language, "closing")), RunEvaluation()]


def close(c: InterviewContext, at: float, reason: AnswerEndReason) -> list[Effect]:
    """Save the answer, then ask the next question (or move on / finish)."""
    cur = c.cursor
    saved = SaveAnswer(
        question_id=cur.question_id, question_text=cur.question_text,
        t_question_start=cur.t_question_start, t_question_end=cur.t_question_end,
        t_answer_start=cur.t_answer_start, t_answer_end=cur.t_last_speech or at,
        transcript=" ".join(cur.fragments), end_reason=reason,
    )
    if reason == AnswerEndReason.disconnected:
        return [saved]  # re-asked on rejoin
    if cur.question_index + 1 < len(questions_of(c, cur.phase_index)):
        return [saved, *_ask(c, cur.phase_index, cur.question_index + 1, at)]
    return [saved, *enter_phase(c, cur.phase_index + 1, at)]


def on_playout(c: InterviewContext, at: float, r: TimingRules) -> list[Effect]:
    """The worker finished playing our last line: windows count from now."""
    cur = c.cursor
    if cur is None:
        return []
    if cur.t_question_end is None:
        cur.t_question_end = at
    if cur.answer_open:
        if cur.stage > 0:
            cur.due = at + r.answer_confirm_s
    elif not cur.reread_offered:
        cur.due = at + r.reread_offer_s
    return []


def on_speech_started(c: InterviewContext, at: float) -> list[Effect]:
    cur = c.cursor
    if cur is not None:
        if not cur.answer_open:
            cur.answer_open, cur.t_answer_start = True, at
        cur.due = None  # speaking: nothing is due until the segment ends
    return []


def on_speech(c: InterviewContext, text: str, ts_start: float, ts_end: float,
              r: TimingRules) -> list[Effect]:
    cur = c.cursor
    if cur is None:
        return []
    intent = reply_intent(text, cur.stage)
    if intent == "repeat":
        return _ask(c, cur.phase_index, cur.question_index, ts_end)
    if intent == "done" and (cur.answer_open or cur.stage > 0):
        if cur.t_answer_start is None:
            cur.t_answer_start = ts_start
        return close(c, ts_end, AnswerEndReason.said_done)
    if not cur.answer_open:
        cur.answer_open, cur.t_answer_start = True, ts_start
    if text.strip():
        cur.fragments.append(text.strip())
    cur.t_last_speech, cur.stage = ts_end, 0  # talking again: back to listening
    cur.due = ts_end + r.answer_silence_s
    return []


def on_answer_done(c: InterviewContext, at: float) -> list[Effect]:
    cur = c.cursor
    if cur is None:
        return []
    if cur.t_answer_start is None:
        cur.t_answer_start = at
    return close(c, at, AnswerEndReason.button)


def on_mic_silent(c: InterviewContext, at: float) -> list[Effect]:
    cur = c.cursor
    if cur is None or cur.still_there_asked:
        return []
    cur.still_there_asked = True
    return [_say(c, "still_there")]  # never closes or ends (SOW-03 §3.1)


def on_tick(c: InterviewContext, now: float, r: TimingRules) -> list[Effect]:
    cur = c.cursor
    if cur is None or cur.due is None or now < cur.due:
        return []
    if not cur.answer_open:
        cur.reread_offered, cur.due = True, None
        return [_say(c, "reread_offer")]
    if cur.stage == 0:
        cur.stage, cur.due = 1, now + r.answer_confirm_s
        return [_say(c, "are_you_done")]
    if cur.stage == 1:
        cur.stage, cur.due = 2, now + r.answer_confirm_s
        return [_say(c, "move_on_check")]
    return close(c, now, AnswerEndReason.silence_confirmed)


def on_left(c: InterviewContext, at: float) -> list[Effect]:
    """A drop closes the open answer (kept) and re-asks the question on rejoin."""
    cur = c.cursor
    if cur is None or not cur.answer_open:
        return []
    return close(c, at, AnswerEndReason.disconnected)


def on_resume(c: InterviewContext, at: float) -> list[Effect]:
    """After a pause: read the current question again (its answer starts over)."""
    cur = c.cursor
    if cur is None:
        return enter_phase(c, c.phase_index, at)
    return _ask(c, cur.phase_index, cur.question_index, at)


def on_rejoin(c: InterviewContext, at: float) -> list[Effect]:
    cur = c.cursor
    if cur is None:
        return enter_phase(c, c.phase_index, at)
    rejoin = SayLine(line_id="rejoin", text=line(c.request.language, "rejoin"))
    return [rejoin, *_ask(c, cur.phase_index, cur.question_index, at)]
