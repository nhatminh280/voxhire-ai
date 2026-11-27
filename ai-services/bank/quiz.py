"""Kho quiz trắc nghiệm song ngữ (`bank/quiz/<area>.json`): model, nạp, kiểm (`quiz-check`), tóm tắt.

    load_quiz(root) -> list[Question]      # mọi *.json trong thư mục; QuizError (có .problems) khi file / câu sai hình dạng
    check_quiz(questions) -> list[str]     # các vấn đề của luật nội dung (rỗng = sạch)
    summary(questions) -> dict             # đếm theo area × difficulty và theo chữ cái đáp án

Định dạng file và luật nội dung: .superpowers/sdd/kho-de/huong-dan-quiz.md. Hình dạng (model, strict): đúng các trường của hướng dẫn, `answer` A-D,
đúng 4 phương án mỗi ngôn ngữ, `level` khớp `difficulty` (easy→junior, medium→mid, hard→senior), `source.kind == "original"`, `area` của câu = `area` của file
= tên file. `check_quiz` kiểm phần còn lại (luật 2, phần có thể kiểm bằng máy của luật 1 / 9 / 10): id duy nhất, 4 phương án khác nhau (strip + lower),
không có "all / none of the above" (và bản tiếng Việt), prompt / explanation không rỗng, khối code ``` trong prompt giống hệt giữa en và vi,
`est_seconds` > 0, câu gần trùng (Jaccard trên tập từ của phần chữ của `prompt.en` — bỏ các khối code — >= `NEAR_DUPLICATE`; câu gần như toàn code, phần chữ
< `MIN_PROSE_WORDS` từ, thì chỉ coi là trùng khi code giống hệt sau khi gộp khoảng trắng).
"""
import json
import re
import unicodedata
from collections import Counter
from itertools import combinations
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from bank import paths

LANGS = ("en", "vi")
LETTERS = ("A", "B", "C", "D")
DIFFICULTIES = ("easy", "medium", "hard")
LEVELS = {"easy": "junior", "medium": "mid", "hard": "senior"}
NEAR_DUPLICATE = 0.6  # Jaccard của tập từ (phần chữ của prompt.en, không tính khối code) từ ngưỡng này: coi là gần trùng
MIN_PROSE_WORDS = 8  # số từ KHÁC NHAU; câu có code mà phần chữ ít từ hơn ("What does this Java 17 program print?" = 7 từ): gần như toàn code, Jaccard của chữ vô nghĩa → so khối code thay vì so chữ

QuizId = Annotated[str, StringConstraints(pattern=r"^q-[0-9]{4}$")]  # [0-9], không \d: Unicode digits không được qua
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)]
Area = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)]


def _not_blank(text: str) -> str:
    if not text.strip():
        raise ValueError("option is empty or only whitespace")
    return text


Option = Annotated[str, AfterValidator(_not_blank)]
Four = Annotated[list[Option], Field(min_length=4, max_length=4)]

_BANNED = re.compile(  # \s+ và \b: "all  of\nthe above" cũng bị bắt, "overall of the above" thì không
    r"\b(?:all\s+of\s+the\s+above|none\s+of\s+the\s+above|tất\s+cả\s+(?:các\s+)?(?:đáp\s+án|phương\s+án)\s+(?:trên|đều)|không\s+(?:có\s+)?(?:đáp\s+án|phương\s+án)\s+nào)\b",
    re.IGNORECASE,
)
_CODE_BLOCK = re.compile(r"```.*?```", re.DOTALL)
_WORD = re.compile(r"\w+")


class QuizError(ValueError):
    """Kho quiz không nạp được: `problems` liệt kê từng file / câu sai (`str(e)` nối chúng lại)."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems))


def default_root() -> Path:
    """Kho quiz (commit): ai-services/bank/quiz."""
    return paths.AI_SERVICES / "bank" / "quiz"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Bilingual(_Strict):
    """Văn bản hai ngôn ngữ. Rỗng / toàn khoảng trắng do `check_quiz` báo (kèm id câu), không phải model."""

    en: str
    vi: str


class Options(_Strict):
    en: Four
    vi: Four


class Source(_Strict):
    kind: Literal["original"]
    author: Annotated[str, StringConstraints(min_length=1)]


class Question(_Strict):
    id: QuizId
    version: Annotated[int, Field(ge=1)]
    area: Area
    skill: Slug
    difficulty: Literal["easy", "medium", "hard"]
    level: Literal["junior", "mid", "senior"]
    prompt: Bilingual
    options: Options
    answer: Literal["A", "B", "C", "D"]
    explanation: Bilingual
    tags: Annotated[list[Slug], Field(min_length=1, max_length=3)]
    est_seconds: int  # > 0 do `check_quiz` báo
    source: Source

    @model_validator(mode="after")
    def _level_matches_difficulty(self) -> "Question":
        if self.level != LEVELS[self.difficulty]:
            raise ValueError(f"level {self.level!r} does not match difficulty {self.difficulty!r} (expected {LEVELS[self.difficulty]!r})")
        return self

    @property
    def answer_index(self) -> int:
        return LETTERS.index(self.answer)


class QuizFile(_Strict):
    area: Area
    questions: list[dict]  # từng câu được kiểm riêng để báo mọi câu sai trong một lần


# ---------------------------------------------------------------- nạp

def _where(loc: tuple) -> str:
    return ".".join(str(p) for p in loc) or "(question)"


def load_quiz(root: Path) -> list[Question]:
    """Mọi `*.json` trong `root` (theo tên file), theo thứ tự trong file. `area` của file = tên file (không đuôi), `area` của từng câu = `area` của file.
    QuizError (liệt kê mọi file / câu sai, không dừng ở chỗ sai đầu tiên) khi `root` không phải thư mục hoặc có file / câu không hợp lệ."""
    root = Path(root)
    if not root.is_dir():
        raise QuizError([f"quiz root not found: {root}"])
    questions: list[Question] = []
    problems: list[str] = []
    for path in sorted(root.glob("*.json")):
        name = path.name
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:  # UnicodeDecodeError là ValueError
            problems.append(f"{name}: cannot read: {e}")
            continue
        try:
            head = QuizFile.model_validate(doc)
        except ValidationError as e:
            problems += [f"{name}: {_where(err['loc'])}: {err['msg']}" for err in e.errors()]
            continue
        if head.area != path.stem:
            problems.append(f"{name}: area {head.area!r} is not the file name {path.stem!r}")
        for i, raw in enumerate(head.questions):
            label = raw.get("id") if isinstance(raw.get("id"), str) else f"#{i}"
            try:
                q = Question.model_validate(raw)
            except ValidationError as e:
                problems += [f"{name} {label}: {_where(err['loc'])}: {err['msg']}" for err in e.errors()]
                continue
            if q.area != head.area:
                problems.append(f"{name} {q.id}: area {q.area!r} is not the area of the file {head.area!r}")
                continue
            questions.append(q)
    if problems:
        raise QuizError(problems)
    return questions


# ---------------------------------------------------------------- kiểm

def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text)  # tiếng Việt: dấu dựng sẵn hay tổ hợp đều khớp cụm cấm


def _words(text: str) -> frozenset[str]:
    return frozenset(_WORD.findall(_norm(text).lower()))


def code_blocks(text: str) -> list[str]:
    """Các khối ```…``` của `text` (gồm cả hàng rào), theo thứ tự."""
    return _CODE_BLOCK.findall(text.replace("\r\n", "\n"))


def prose_words(text: str) -> frozenset[str]:
    """Tập từ (chữ thường, bỏ dấu câu) của `text` sau khi bỏ các khối code: code đọc-đoán-kết-quả hay chung khung (`total = 0`, `return total`) dù hỏi chuyện khác nhau."""
    return _words(_CODE_BLOCK.sub(" ", text.replace("\r\n", "\n")))


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def _squeeze(blocks: list[str]) -> list[str]:
    return [" ".join(b.split()) for b in blocks]


def near_duplicate(a: Question, b: Question) -> "str | None":
    """Lý do `a` và `b` gần trùng (để ghép vào thông báo), None nếu không. Mặc định: Jaccard của chữ (không tính code) của prompt.en >= `NEAR_DUPLICATE`.
    Khi cả hai có khối code và một trong hai có phần chữ < `MIN_PROSE_WORDS` từ (gần như toàn code, chữ chỉ là "What does this print?"):
    chỉ trùng khi code giống hệt sau khi gộp khoảng trắng."""
    wa, wb = prose_words(a.prompt.en), prose_words(b.prompt.en)
    ca, cb = _squeeze(code_blocks(a.prompt.en)), _squeeze(code_blocks(b.prompt.en))
    if ca and cb and min(len(wa), len(wb)) < MIN_PROSE_WORDS:
        return "identical code" if ca == cb else None
    score = jaccard(wa, wb)
    return f"jaccard {score:.2f}" if score >= NEAR_DUPLICATE else None


def check_quiz(questions: list[Question]) -> list[str]:
    """Các vấn đề của kho (rỗng = sạch), mỗi vấn đề một dòng bắt đầu bằng id câu (hoặc `duplicate id` / `near-duplicate`)."""
    problems: list[str] = []
    seen: dict[str, str] = {}  # id → area của câu đầu tiên
    reported: set[str] = set()
    for q in questions:
        if q.id in seen and q.id not in reported:
            reported.add(q.id)
            problems.append(f"duplicate id {q.id} ({seen[q.id]}, {q.area})")
        seen.setdefault(q.id, q.area)
        if q.est_seconds <= 0:
            problems.append(f"{q.id}: est_seconds {q.est_seconds} is not > 0")
        for lang in LANGS:
            opts = getattr(q.options, lang)
            if len({o.strip().lower() for o in opts}) != len(opts):
                problems.append(f"{q.id}: options[{lang}] are not 4 distinct")
            for field in ("prompt", "explanation"):
                if not getattr(getattr(q, field), lang).strip():
                    problems.append(f"{q.id}: empty {field}[{lang}]")
            if any(_BANNED.search(_norm(text)) for text in (getattr(q.prompt, lang), *opts)):  # từng đoạn riêng: cụm không ghép qua ranh giới prompt / phương án
                problems.append(f"{q.id}: banned phrase (all / none of the above) [{lang}]")
        en, vi = code_blocks(q.prompt.en), code_blocks(q.prompt.vi)
        if en != vi:
            how = f"{len(en)} code blocks in en, {len(vi)} in vi" if len(en) != len(vi) else "a code block differs"
            problems.append(f"{q.id}: prompt code blocks are not identical between en and vi ({how})")
    for a, b in combinations(questions, 2):
        why = near_duplicate(a, b)
        if why:
            problems.append(f"near-duplicate {a.id} / {b.id} ({why})")
    return problems


def check_root(root: Path) -> "tuple[list[Question], list[str]]":
    """Nạp `root` rồi kiểm: `(questions, problems)`. Kho không nạp được → `([], các lỗi của QuizError)`; kho trống → `([], ["no quiz question in <root>"])`.
    Một chỗ duy nhất cho `quiz-check` và `export-team`: `problems` rỗng ⇔ kho nạp được, không trống và sạch."""
    try:
        questions = load_quiz(root)
    except QuizError as e:
        return [], list(e.problems)
    if not questions:
        return [], [f"no quiz question in {root}"]
    return questions, check_quiz(questions)


# ---------------------------------------------------------------- tóm tắt

def summary(questions: list[Question]) -> dict:
    """`{"total", "by_area": {area: {easy, medium, hard, total}}, "by_difficulty": {...}, "by_answer": {A, B, C, D}}`: area theo thứ tự xuất hiện."""
    by_area: dict[str, dict[str, int]] = {}
    for q in questions:
        row = by_area.setdefault(q.area, {**dict.fromkeys(DIFFICULTIES, 0), "total": 0})
        row[q.difficulty] += 1
        row["total"] += 1
    by_difficulty = Counter(q.difficulty for q in questions)
    by_answer = Counter(q.answer for q in questions)
    return {
        "total": len(questions),
        "by_area": by_area,
        "by_difficulty": {d: by_difficulty[d] for d in DIFFICULTIES},
        "by_answer": {letter: by_answer[letter] for letter in LETTERS},
    }
