import io
import re

from docx import Document
from pypdf import PdfReader

from app.schemas.cv import CVFields

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(?:(?:\+?\d{1,3})?[\s.-]?)?(?:\(?\d{2,4}\)?[\s.-]?){2,4}\d{2,4}")

# Common section headers found in CVs (English + Vietnamese).
SECTION_ALIASES = {
    "skills": ["skills", "technical skills", "kỹ năng", "kĩ năng"],
    "experience": [
        "experience",
        "work experience",
        "employment",
        "kinh nghiệm",
        "kinh nghiệm làm việc",
    ],
    "education": ["education", "academic", "học vấn", "trình độ học vấn"],
    "summary": ["summary", "objective", "profile", "about", "giới thiệu", "mục tiêu"],
}


def _read_pdf(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    parts = [page.extract_text() or "" for page in reader.pages]
    return "\n".join(parts)


def _read_docx(data: bytes) -> str:
    doc = Document(io.BytesIO(data))
    return "\n".join(p.text for p in doc.paragraphs)


def _read_plain(data: bytes) -> str:
    return data.decode("utf-8", errors="ignore")


def extract_raw_text(filename: str, data: bytes) -> str:
    name = (filename or "").lower()
    if name.endswith(".pdf"):
        return _read_pdf(data)
    if name.endswith(".docx"):
        return _read_docx(data)
    return _read_plain(data)


def _which_section(line: str) -> str | None:
    cleaned = line.strip().lower().rstrip(":")
    for section, aliases in SECTION_ALIASES.items():
        if cleaned in aliases:
            return section
    return None


def _guess_name(lines: list[str]) -> str | None:
    for line in lines[:5]:
        candidate = line.strip()
        if not candidate or EMAIL_RE.search(candidate) or PHONE_RE.search(candidate):
            continue
        words = candidate.split()
        if 1 < len(words) <= 5 and all(w[:1].isalpha() for w in words):
            return candidate
    return None


def parse_fields(raw_text: str) -> CVFields:
    lines = [ln for ln in raw_text.splitlines()]
    non_empty = [ln for ln in lines if ln.strip()]

    email_match = EMAIL_RE.search(raw_text)
    phone_match = PHONE_RE.search(raw_text)

    sections: dict[str, list[str]] = {key: [] for key in SECTION_ALIASES}
    current: str | None = None
    for line in lines:
        section = _which_section(line)
        if section is not None:
            current = section
            continue
        if current and line.strip():
            sections[current].append(line.strip())

    skills: list[str] = []
    for line in sections["skills"]:
        skills.extend(p.strip() for p in re.split(r"[,;•|/]", line) if p.strip())

    summary_text = " ".join(sections["summary"]).strip() or None

    return CVFields(
        name=_guess_name(non_empty),
        email=email_match.group(0) if email_match else None,
        phone=phone_match.group(0).strip() if phone_match else None,
        summary=summary_text,
        skills=skills[:50],
        experience=sections["experience"][:50],
        education=sections["education"][:50],
        raw_text=raw_text,
    )


def extract_cv(filename: str, data: bytes) -> CVFields:
    raw = extract_raw_text(filename, data)
    return parse_fields(raw)
