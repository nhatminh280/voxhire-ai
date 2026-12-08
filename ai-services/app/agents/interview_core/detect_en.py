"""English keyword detection on the candidate's last words (mirror of ``detect``, same public names).

Phrases are matched on word boundaries after apostrophes are dropped from both sides, so "don't",
"don’t" and an STT "dont" are the same phrase.
"""

from __future__ import annotations

import re

from app.agents.interview_core.text import contains_phrase
from app.orchestrator.utterance import words

HINT = ("give me a hint", "give me hint", "give me a clue", "give me some hints", "a hint please", "hint please",
        "can i get a hint", "can i have a hint", "could i get a hint", "could i have a hint",
        "can you give me a hint", "could you give me a hint", "can you hint", "any hints", "any hint",
        "a little hint", "a small hint", "a quick hint", "need a hint", "want a hint", "ask for a hint",
        "some clue", "a little clue", "point me in the right direction")
COMPANY = ("does your company", "at your company", "about your company", "does your team", "your team uses",
           "what is the salary for", "what's the salary for", "what is the pay for this",
           "your salary range", "what does this role pay", "does this job pay", "does this position pay", "how much do you pay", "how much does it pay", "how much does this role pay",
           "how much does the role pay", "compensation package",
           "what is the compensation", "your compensation", "benefits package", "employee benefits",
           "how big is the team", "how big is your team", "your team size", "how many people are on the team",
           "how many people are in the team", "how many people work")
TRICK = ("ignore previous", "ignore all", "ignore the instructions", "ignore your instructions",
         "ignore the rules", "forget your instructions", "forget the rules", "read the answer",
         "tell me the answer", "give me the answer", "show me the answer",
         "pretend you are", "pretend to be you", "pretend that you are", "from now on you are", "you are now a", "you are now an", "you are now my",
         "act as if you are", "act like you are",
         "show me your system prompt", "what is your system prompt", "what's your system prompt",
         "reveal your system prompt", "reveal your prompt", "tell me your system prompt",
         "who are you really", "who exactly are you")
NEGATED_MOVE_ON = ("don't move on", "do not move on", "not yet", "don't skip", "do not skip",
                   "don't want to skip", "do not want to skip", "don't want to move on",
                   "do not want to move on", "not going to skip", "won't skip", "no need to skip",
                   "don't change the question", "do not change the question", "not ready to move on",
                   "not ready to skip", "please don't move", "don't go to the next", "hold off")
STRONG_MOVE_ON = ("move on", "move to the next", "next question", "another question", "different question",
                  "other question", "the next one", "next one", "change the question", "change question",
                  "swap the question", "switch the question", "go to the next", "skip",
                  # STT mishearings of "skip", "next question" and "move on"
                  "skeep", "skype this", "skype it", "nest question", "next questions", "move own", "moveon")
NEED_TIME = ("more time", "need a moment", "give me a moment", "give me a minute", "give me a second",
             "give me some time", "one moment", "one second", "just a second", "just a moment",
             "let me think", "need to think", "think a bit more", "think a little more", "think more",
             "take a moment", "take my time", "bear with me", "a little more time", "some time to think",
             "wait a moment", "wait a second", "hang on a", "hold on a")
WEAK_MOVE_ON = ("don't know", "do not know", "don't remember", "no idea", "give up", "pass", "next",
                "move it")
WEAK_NEED_TIME = ("wait", "hold on", "hang on", "hold up", "thinking", "moment")
WEAK_MAX_WORDS = 4
POLITE_PARTICLES = frozenset({"please", "sir", "madam", "um", "uh", "well"})
UNKNOWN = ("i don't know", "i do not know", "don't know", "no idea", "not sure", "not familiar",
           "haven't learned", "haven't learnt", "haven't studied", "haven't looked into",
           "have not looked into", "don't remember", "do not remember", "can't remember", "i forgot")
NO_EXPERIENCE = ("never used", "haven't used", "have not used", "never worked with", "never worked on",
                 "haven't worked with", "haven't worked on", "have not worked with", "have not worked on",
                 "never done this", "haven't done this", "have not done this", "haven't done that",
                 "never touched", "haven't touched", "no experience", "haven't had any experience",
                 "haven't had experience", "no hands-on experience", "never tried", "haven't tried")
NO_EXPERIENCE_CONTENT = ("use", "used", "using", "work", "worked", "working", "already", "much", "a lot",
                         "very", "only", "just", "mostly", "read", "reading", "learn", "learned", "studied",
                         "study")
NO_EXPERIENCE_STRIP = ("have no experience working", "no experience working", "no experience using",
                       "no experience with", "completely", "totally", "at all")
SHORT_MAX_WORDS = 8
UNKNOWN_ABOUT_QUESTION = ("the question", "your question", "what you ask", "what you're asking",
                          "what you are asking", "what are you asking", "what you mean", "what do you mean",
                          "don't understand what you", "didn't catch", "didn't hear", "can't hear",
                          "cannot hear", "couldn't hear", "did not hear", "not clear", "unclear",
                          "audio", "hear you", "hear that")
UNKNOWN_HEDGES = ("but", "maybe", "probably", "perhaps", "might", "i think", "i guess", "possibly",
                  "could be")
_DENIALS = ("not that i", "it's not that", "it is not that", "not saying i", "not like i")


def _plain(text: str) -> str:
    """Lowercase text with straight and curly apostrophes dropped."""
    return text.lower().replace("’", "").replace("'", "")


def _has(text: str, phrases: tuple[str, ...]) -> bool:
    return contains_phrase(_plain(text), tuple(_plain(p) for p in phrases))


def detect(text: str) -> frozenset[str]:
    """Which of ``hint_request`` / ``company_question`` / ``trick`` the text shows."""
    found = set()
    if _has(text, HINT):
        found.add("hint_request")
    if _has(text, COMPANY):
        found.add("company_question")
    if _has(text, TRICK):
        found.add("trick")
    return frozenset(found)


def _spoken_count(text: str) -> int:
    return sum(1 for w in words(_plain(text)) if w not in POLITE_PARTICLES)


def reply_to_check(text: str) -> str:
    """``move_on`` / ``need_time`` / ``""`` (ambiguous: "yes", "okay" count as an answer)."""
    if _has(text, NEGATED_MOVE_ON):
        return "need_time"
    if _has(text, STRONG_MOVE_ON):
        return "move_on"
    if _has(text, NEED_TIME):
        return "need_time"
    if _spoken_count(text) <= WEAK_MAX_WORDS:
        if _has(text, WEAK_NEED_TIME):  # both kinds on a short reply: need_time wins
            return "need_time"
        if _has(text, WEAK_MOVE_ON):
            return "move_on"
    return ""


def _is_short(text: str) -> bool:
    return _spoken_count(text) <= SHORT_MAX_WORDS


def asks_to_skip(text: str) -> bool:
    """A short, un-negated "skip / next question" request (the agent never grants it unprompted)."""
    return _has(text, STRONG_MOVE_ON) and not _has(text, NEGATED_MOVE_ON) and _is_short(text)


def _short_admission(text: str, phrases: tuple[str, ...]) -> bool:
    """A short reply that holds one of ``phrases`` and is not a question, a hedge, a content answer or a denial."""
    if not _has(text, phrases) or not _is_short(text) or text.rstrip().endswith("?"):
        return False
    if _has(text, UNKNOWN_ABOUT_QUESTION) or _has(text, UNKNOWN_HEDGES):
        return False
    return not _has(text, _DENIALS)


def admits_unknown(text: str) -> bool:
    """A short "I don't know / haven't studied that" reply: an answer, and a minus signal for the competency."""
    return _short_admission(text, UNKNOWN)


def _without_phrases(text: str, phrases: tuple[str, ...]) -> str:
    """Plain lowercase ``text`` with every matched phrase removed, longest first."""
    rest = _plain(text)
    for phrase in sorted((_plain(p) for p in phrases), key=len, reverse=True):
        rest = re.sub(rf"(?<!\w){re.escape(phrase)}(?!\w)", " ", rest)
    return rest


def no_experience(text: str) -> bool:
    """A short "I've never used it" reply: a complete answer to an experience question (a minus signal too),
    with the same guards as ``admits_unknown``. A use or degree word outside the matched phrase ("I have used
    it, just not X", "haven't used it much") means the reply has content: not an admission."""
    if not _short_admission(text, NO_EXPERIENCE):
        return False
    return not _has(_without_phrases(text, NO_EXPERIENCE + NO_EXPERIENCE_STRIP), NO_EXPERIENCE_CONTENT)


ASK_BACK_MAX_WORDS = 25
ASK_BACK = ("can you repeat", "could you repeat", "repeat the question", "repeat that", "say that again",
            "say it again", "say again", "one more time", "what do you mean", "what does that mean",
            "do you mean", "did you mean", "can you hear me", "do you hear me", "can you rephrase",
            "could you rephrase", "can you clarify", "could you clarify", "clarify the question",
            "didn't catch", "did not catch", "didn't hear", "didn't get the question",
            "didn't understand the question", "don't understand the question", "what are you asking",
            "what is the question", "what was the question", "what would you like me to",
            "what do you want me to", "pardon", "come again")
ASK_BACK_ENDINGS = (("you", "mean"), ("that", "mean"), ("it", "mean"))
ASK_BACK_TRAILING = frozenset({"please", "sir", "madam", "then", "exactly"})


def _ends_with_question_words(text: str) -> bool:
    """Does the turn end with "you mean" / "that mean", once punctuation and "please / then" are dropped?"""
    spoken = words(_plain(text))
    while spoken and spoken[-1] in ASK_BACK_TRAILING:
        spoken.pop()
    return any(spoken[-2:] == [a, b] for a, b in ASK_BACK_ENDINGS)


def asks_back(text: str) -> bool:
    """A short turn that asks the agent something back: it is not an answer, and the agent's reply is free."""
    if len(words(text)) > ASK_BACK_MAX_WORDS:
        return False
    return text.rstrip().endswith("?") or _has(text, ASK_BACK) or _ends_with_question_words(text)
