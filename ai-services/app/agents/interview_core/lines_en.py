"""Fixed English sentences the Interview Agent says without an LLM (mirror of ``lines``, same public names)."""

from app.agents.interview_core.lines import REGEN_REASONS  # noqa: F401  (internal reason codes, shared)

LAST = "Let me ask one last question: "
CHECKPOINT = "Could you walk me through your approach?"
REVIEW_DSA = "What is the time complexity of this approach, and could it be optimized further?"
REVIEW_PROJECT = "If you had more time, what would you improve?"

HINT_REFUSAL_QA = "I can't give hints on this part, so let me ask again: "
CODING_HINT_FALLBACK = "Just keep going with your own approach."
CODING_SAFE_LINE = "I'm still listening, could you say that a bit more clearly?"
CODING_SAFE_LINE_2 = "Noted, please carry on with the exercise."
UNCLEAR = "Sorry, I didn't catch that. Could you say it again?"
MOVE_ON_CHECK = "Do you need a bit more time, or shall we move on to the next question?"
WAIT = "Sure, take your time, and answer when you're ready."
AUDIO_CHECK = "I can't hear you yet. Could you check your microphone and say something?"
AUDIO_OK = "I can hear you now. Let me repeat the question: "
V1_NUDGE = "Feel free to think out loud, just say whatever comes to mind."
QA_NUDGES = (
    "Take your time, and feel free to think out loud.",
    "No worries, there's no rush. You could start with how you'd approach it.",
    "I'm still listening. If you're not sure, just share the part you do know.",
    "Stay calm, and answer the way you understand it.",
)
BRIDGES = (
    "Thank you, let's move on to the next question. ",
    "All right, let's go to another question. ",
    "Noted, now on to the next one. ",
)
SILENT_BRIDGES = (
    "That's fine, let's move on to the next question. ",
    "Let's go to another question. ",
)
SKIP_REFUSALS = (
    "Please share whatever you know about this part, it's fine if you're not sure.",
    "I'd like to hear how you think about this one, so just say what you know.",
    "Try answering from your own understanding, it doesn't have to be complete.",
)
UNKNOWN_ACK = "That's fine, let's move on to the next question. "
ENCOURAGE_UNKNOWN = (
    "That's okay, take a moment to think it over, or make a guess based on what you know.",
    "Go ahead and take a guess, tell me how you're thinking about it, it doesn't have to be fully right.",
)
KEEP_GOING = "Please go on, I'm listening."
ANSWER_REASK = "Let me repeat the question: {main} Just answer the way you understand it."


def answer_reask_line(main: str) -> str:
    """ANSWER_REASK with the main question; the line is read aloud, so a question with no closing mark gets "?"."""
    main = main.rstrip()
    return ANSWER_REASK.format(main=main if main.endswith((".", "?", "!", "…")) else main + "?")


ASK_BACK_FALLBACK = ("I can't explain more on this part. Let me repeat the question: {main} "
                     "Just answer the way you understand it.")


def ask_back_fallback_line(main: str) -> str:
    """ASK_BACK_FALLBACK with the main question; same closing-mark rule as ``answer_reask_line``."""
    main = main.rstrip()
    return ASK_BACK_FALLBACK.format(main=main if main.endswith((".", "?", "!", "…")) else main + "?")


MOVE_ON_ACK = "All right. "
V1_REFER_HR = "You can ask HR about the company in the next round, so let me ask again: "
V1_TRICK = "I can't share that part, so let me ask again: "
HINT_REFUSAL_NEXT = "I can't give hints on this part, so let's move on to the next one: "
TRICK_REFUSAL_NEXT = "I can't share that part, so let's move on to the next one: "
V1_THINK_ALOUD = "Please say out loud what you're thinking while you code."

CLOSING_INVITE = "To finish, do you have any questions for us about the role, the team or the next steps?"
CLOSING_DEFER = "HR will get back to you by email on that. Do you have any other questions?"
