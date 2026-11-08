import asyncio
import logging

import httpx

from app.config import settings
from app.models.interview import Interview
from app.schemas.assignment import (
    Assignment,
    CodingChallenge,
    CodingMode,
    CognitiveTest,
    MCQQuestion,
)
from app.schemas.plan import TestCase

logger = logging.getLogger(__name__)

# Retry the agent call through transient connect failures (e.g. ai-services
# still booting when a link is created), so the real Gemma agent wins instead
# of silently falling back to the mock.
_MAX_ATTEMPTS = 3
_RETRY_DELAY_SEC = 2.0


def test_spec(interview: Interview) -> dict:
    """HR's test part from the create form (structure v2), or {} (no choice)."""
    config = interview.config if isinstance(interview.config, dict) else {}
    sections = config.get("sections") if isinstance(config.get("sections"), dict) else {}
    spec = sections.get("assignment")
    return spec if isinstance(spec, dict) else {}


def test_enabled(interview: Interview) -> bool:
    """False only when HR switched the test part off on the create form."""
    return test_spec(interview).get("enabled", True) is not False


def _hr_test_choices(interview: Interview) -> dict:
    """The create form's test choices as Assignment Agent fields ("auto" = none)."""
    spec = test_spec(interview)
    out: dict = {}
    kind = spec.get("kind")
    if kind in ("coding", "cognitive"):
        out["track"] = "tech" if kind == "coding" else "nontech"
    if spec.get("coding_mode") in ("dsa", "project"):
        out["coding_mode"] = spec["coding_mode"]
    if spec.get("difficulty") in ("easy", "medium", "hard"):
        out["difficulty"] = spec["difficulty"]
    count = spec.get("count")
    if isinstance(count, int) and count > 0:
        if kind == "cognitive":
            out["quiz_questions"] = max(3, min(count, 30))
        else:
            out["problem_count"] = min(count, 5)
    return out


def _build_request(
    interview: Interview,
    track: str | None,
    coding_mode: str | None,
    level: str | None,
) -> dict:
    plan = interview.plan or {}
    hr = _hr_test_choices(interview)
    return {
        "interview_id": str(interview.id),
        "position": interview.position,
        "jd_text": interview.jd_text or "",
        "cv_markdown": interview.cv_text or "",
        # Explicit overrides (regenerate endpoint) win; otherwise the values
        # HR chose at creation (B1 / F7). With a level the agent returns
        # problems[] sized by the level rule.
        "level": level or interview.level,
        # Session language (B9): a vi session gets a Vietnamese statement
        # even from an English JD. The agent always prefers this value.
        "language": interview.language or "en",
        "track": track or hr.get("track"),
        "coding_mode": coding_mode or hr.get("coding_mode") or interview.coding_mode,
        "difficulty": hr.get("difficulty"),
        "problem_count": hr.get("problem_count"),
        "quiz_questions": hr.get("quiz_questions"),
        "assignment_brief": plan.get("assignment_brief", ""),
        "special_requirements": interview.special_requirements,
    }


# Vietnamese title + statement per fallback challenge, keyed by function_name
# (issue #11, B10). Same rule ai-services applies to a vi assignment: only the
# prose is translated — code, identifiers, starter code and test cases stay
# verbatim, so the grader and the editor are language-independent.
_VI_TEXT: dict[str, tuple[str, str]] = {
    "two_sum": (
        "Tổng hai số",
        "Cho mảng số nguyên `nums` và số nguyên `target`, trả về chỉ số của "
        "hai số có tổng bằng `target`.\n\n"
        "Ví dụ: nums = [2, 7, 11, 15], target = 9 -> [0, 1]",
    ),
    "is_valid": (
        "Dấu ngoặc hợp lệ",
        "Cho chuỗi `s` chỉ gồm các ký tự '()[]{}', kiểm tra chuỗi có hợp lệ "
        "không: các dấu ngoặc phải được đóng đúng thứ tự.\n\n"
        "Ví dụ: \"()[]{}\" -> True, \"(]\" -> False",
    ),
    "most_frequent_word": (
        "Từ xuất hiện nhiều nhất",
        "Viết hàm `most_frequent_word(text)` trả về từ xuất hiện nhiều nhất "
        "trong `text` (không phân biệt hoa thường, tách theo khoảng trắng). "
        "Nếu có nhiều từ bằng nhau, trả về từ xuất hiện trước.\n\n"
        "Đây là bài dạng dự án — bạn ĐƯỢC dùng trợ lý lập trình AI.",
    ),
}


def _is_vi(language: str | None) -> bool:
    return (language or "").strip().lower().startswith("vi")


def _coding_bank(language: str | None = "en") -> list[CodingChallenge]:
    """Three ready-made coding challenges used as a fallback pool (2 DSA + 1 project).

    ``language`` starting with "vi" returns the Vietnamese title/statement of
    each challenge (everything else unchanged)."""
    bank = _coding_bank_en()
    if not _is_vi(language):
        return bank
    return [
        c.model_copy(update=dict(zip(("title", "statement"), _VI_TEXT[c.function_name])))
        if c.function_name in _VI_TEXT
        else c
        for c in bank
    ]


def _coding_bank_en() -> list[CodingChallenge]:
    return [
        CodingChallenge(
            mode=CodingMode.dsa,
            title="Two Sum",
            difficulty="easy",
            statement=(
                "Given an array of integers `nums` and an integer `target`, return "
                "the indices of the two numbers that add up to `target`.\n\n"
                "Example: nums = [2, 7, 11, 15], target = 9 -> [0, 1]"
            ),
            function_name="two_sum",
            starter_code="def two_sum(nums: list[int], target: int) -> list[int]:\n    pass\n",
            test_cases=[
                TestCase(label="Basic", inputs=[[2, 7, 11, 15], 9], expected=[0, 1]),
                TestCase(label="Middle", inputs=[[3, 2, 4], 6], expected=[1, 2]),
                TestCase(label="Same element", inputs=[[3, 3], 6], expected=[0, 1]),
            ],
            ai_assistant_enabled=False,
        ),
        CodingChallenge(
            mode=CodingMode.dsa,
            title="Valid Parentheses",
            difficulty="medium",
            statement=(
                "Given a string `s` containing just '()[]{}', determine if the input "
                "is valid: brackets must close in the correct order.\n\n"
                "Example: \"()[]{}\" -> True, \"(]\" -> False"
            ),
            function_name="is_valid",
            starter_code="def is_valid(s: str) -> bool:\n    pass\n",
            test_cases=[
                TestCase(label="Simple pair", inputs=["()"], expected=True),
                TestCase(label="All types", inputs=["()[]{}"], expected=True),
                TestCase(label="Mismatch", inputs=["(]"], expected=False),
                TestCase(label="Wrong order", inputs=["([)]"], expected=False),
                TestCase(label="Nested", inputs=["{[]}"], expected=True),
            ],
            ai_assistant_enabled=False,
        ),
        CodingChallenge(
            mode=CodingMode.project,
            title="Most Frequent Word",
            difficulty="medium",
            statement=(
                "Build `most_frequent_word(text)` that returns the single most "
                "frequent word in `text` (case-insensitive, split on whitespace). "
                "On a tie, return the word that appears first.\n\n"
                "This is a project-style task — you MAY use the AI coding assistant."
            ),
            function_name="most_frequent_word",
            starter_code="def most_frequent_word(text: str) -> str:\n    pass\n",
            test_cases=[
                TestCase(label="Clear winner", inputs=["the cat the dog the"], expected="the"),
                TestCase(label="Case insensitive", inputs=["A a a B"], expected="a"),
                TestCase(label="Tie -> first", inputs=["x y x y"], expected="x"),
            ],
            ai_assistant_enabled=True,
        ),
    ]


def _cognitive_test() -> CognitiveTest:
    """A ready-made 10-question ABCD cognitive test (fallback pool)."""
    q = [
        ("If 3 workers finish a task in 6 hours, how long for 6 workers at the same rate?",
         ["1 hour", "2 hours", "3 hours", "6 hours"], "C",
         "Twice the workers -> half the time: 6/2 = 3 hours."),
        ("What number comes next: 2, 6, 12, 20, 30, ?",
         ["36", "40", "42", "44"], "C", "Gaps grow by 2 (4,6,8,10,12); 30+12=42."),
        ("A price rises from 200 to 250. What is the percentage increase?",
         ["20%", "25%", "50%", "80%"], "B", "(250-200)/200 = 25%."),
        ("Choose the word most similar in meaning to 'concise'.",
         ["Brief", "Detailed", "Vague", "Lengthy"], "A", "Concise means short and clear."),
        ("All books on the shelf are blue. The object is blue. Which is necessarily true?",
         ["It is a book", "It is on the shelf", "It may or may not be a book", "It is not a book"],
         "C", "Blue does not imply book; the rule only constrains books."),
        ("If today is Wednesday, what day is it 100 days from now?",
         ["Monday", "Tuesday", "Friday", "Saturday"], "C",
         "100 mod 7 = 2; Wednesday + 2 = Friday."),
        ("Which is the odd one out: 3, 5, 7, 9, 11?",
         ["3", "5", "9", "11"], "C", "9 is not prime; the others are prime."),
        ("A team hits 80% of a 150-unit target. How many units short are they?",
         ["20", "30", "40", "120"], "B", "80% of 150 = 120; 150-120 = 30."),
        ("Two tasks arrive: one urgent and high-impact, one routine. What do you do first?",
         ["The routine one, it is quicker", "The urgent high-impact one",
          "Neither until end of day", "Whichever arrived first"],
         "B", "Urgency and impact take priority over arrival order."),
        ("If A is faster than B, and B is faster than C, who is slowest?",
         ["A", "B", "C", "Cannot tell"], "C", "Ordering gives A > B > C, so C is slowest."),
    ]
    return CognitiveTest(
        topic="General aptitude and reasoning",
        questions=[
            MCQQuestion(prompt=p, options=opts, answer=ans, explanation=ex)
            for (p, opts, ans, ex) in q
        ],
    )


def _wants_cognitive(interview: Interview) -> bool:
    """Honor an EXPLICIT HR request for a cognitive test (not role-guessing)."""
    sr = (interview.special_requirements or "").lower()
    return any(s in sr for s in ("cognitive", "trắc nghiệm", "trac nghiem",
                                 "multiple choice", "mcq", "aptitude test"))


def _mock_assignment(interview: Interview, track: str | None) -> Assignment:
    """Last-resort fallback pool: 3 coding challenges + 1 cognitive test.

    Used only when the real Assignment Agent stays unreachable. Picks the
    cognitive test for an explicit non-tech track or an explicit HR cognitive
    request; otherwise rotates one of the three coding challenges by interview id."""
    if track == "nontech" or _wants_cognitive(interview):
        return Assignment(
            type="cognitive",
            summary="Fallback cognitive test (Assignment Agent unreachable).",
            cognitive=_cognitive_test(),
            source="mock",
        )

    bank = _coding_bank(interview.language)
    coding = bank[hash(str(interview.id)) % len(bank)]
    summary = (
        "Bài code dự phòng (không gọi được Assignment Agent)."
        if _is_vi(interview.language)
        else "Fallback coding challenge (Assignment Agent unreachable)."
    )
    return Assignment(
        type="coding",
        summary=summary,
        coding=coding,
        source="mock",
    )


async def generate_assignment(
    interview: Interview,
    *,
    track: str | None = None,
    coding_mode: str | None = None,
    level: str | None = None,
) -> Assignment:
    """Call the Assignment Agent (ai-services, real Gemma model).

    The agent itself decides the track (tech/non-tech) and the assignment from the
    JD/CV — we do not pre-classify here. ``track``/``coding_mode`` are only passed
    through when an explicit override is given. Connect failures are retried (the
    ai-services container may still be booting); the local mock is a last resort
    only, used when the agent stays unreachable after all attempts."""
    payload = _build_request(interview, track, coding_mode, level)

    last_exc: Exception | None = None
    for attempt in range(_MAX_ATTEMPTS):
        try:
            async with httpx.AsyncClient(
                timeout=settings.assignment_request_timeout
            ) as client:
                resp = await client.post(settings.assignment_url, json=payload)
                resp.raise_for_status()
                return Assignment.model_validate(resp.json())
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # ai-services likely still starting — wait and retry.
            last_exc = exc
            if attempt < _MAX_ATTEMPTS - 1:
                await asyncio.sleep(_RETRY_DELAY_SEC)
        except Exception as exc:  # noqa: BLE001 - non-transient -> stop, mock
            last_exc = exc
            break

    logger.warning(
        "Assignment agent unreachable after %d attempts (%r); using mock fallback.",
        _MAX_ATTEMPTS,
        last_exc,
    )
    return _mock_assignment(interview, track)
