"""Mock interview agent.

Manages per-interview conversation state in memory.  When the real Interview
Agent is wired in, replace ``process_message`` with the LLM call.
"""

from app.models.interview import Interview

# interview_id (str) → session dict
_sessions: dict[str, dict] = {}


def _init(interview_id: str, plan: dict) -> dict:
    # Plans are now narrative briefs (no structured question list), so the mock
    # chat agent just runs a short scripted greeting/close. The real Interview
    # Agent (LiveKit voice) reads ``interview_brief`` directly from the plan.
    session: dict = {"questions": [], "current_q": -1, "messages": []}
    _sessions[interview_id] = session
    return session


def process_message(
    interview_id: str, interview: Interview, message: str
) -> tuple[str, bool, int, int]:
    """Process one candidate turn and return the agent reply.

    Returns:
        (response, is_final, question_number, total_questions)
    """
    plan = interview.plan or {}
    session = _sessions.get(interview_id) or _init(interview_id, plan)
    questions = session["questions"]
    total = len(questions)

    if message:
        session["messages"].append({"role": "candidate", "content": message})

    q_idx: int = session["current_q"]

    if q_idx == -1:
        # First call — send greeting + question 1
        session["current_q"] = 0
        if questions:
            reply = (
                f"Hello **{interview.candidate_name or 'there'}**! "
                f"I'm VoxHire, your virtual interviewer for the "
                f"**{interview.position or 'open'}** role. "
                "Relax and answer as naturally as you can.\n\n"
                f"**Question 1/{total}:** {questions[0]}"
            )
            q_num = 1
        else:
            reply = (
                f"Hello **{interview.candidate_name or 'there'}**! "
                "Let's start with a short introduction about yourself."
            )
            q_num = 0
        session["messages"].append({"role": "agent", "content": reply})
        return reply, False, q_num, total

    # Subsequent calls — move to next question
    next_q = q_idx + 1
    session["current_q"] = next_q

    if next_q < total:
        reply = (
            f"Thanks for your answer!\n\n"
            f"**Question {next_q + 1}/{total}:** {questions[next_q]}"
        )
        session["messages"].append({"role": "agent", "content": reply})
        return reply, False, next_q + 1, total

    reply = (
        f"Thank you, **{interview.candidate_name or 'there'}**, for completing the interview! "
        "We'll review your results and get back to you as soon as possible. "
        "Good luck!"
    )
    session["messages"].append({"role": "agent", "content": reply})
    return reply, True, total, total


def get_messages(interview_id: str) -> list[dict]:
    return _sessions.get(interview_id, {}).get("messages", [])
