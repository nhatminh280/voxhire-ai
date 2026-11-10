# phần VI_SYLLABLE (ONSETS .. is_vi_syllable) chép từ evaluation/stt/score_sets.py @ f3e7c93, không sửa logic
"""Từ vựng kỹ thuật của một buổi, dựng từ JD, CV, kế hoạch và đề bài; lớp sửa lỗi ASR và prompt Whisper dùng chung.

Chỉ chữ do HR/Planning/Assignment viết, không có chữ ứng viên. Thứ tự là thứ tự ưu tiên: khi quá `max_terms` thì
phần đứng sau bị cắt.
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:  # chỉ cho type hint; không kéo app.contracts vào bộ đo offline
    from app.contracts import AssignmentContract, PlanContract

MAX_TERMS = 60  # (Claude chọn) prompt Whisper cắt tiếp theo token ở Task 8

# Âm tiết tiếng Việt không dấu: [phụ âm đầu] nguyên âm [phụ âm cuối]; phụ âm đầu dài đứng trước.
ONSETS = ("ngh", "gh", "kh", "nh", "ng", "ph", "th", "tr", "ch", "gi", "qu",
          "b", "c", "d", "g", "h", "k", "l", "m", "n", "p", "q", "r", "s", "t", "v", "x")
NUCLEI = ("ai", "ao", "au", "ay", "eo", "ia", "iu", "oa", "oe", "oi", "ua", "ui", "uy", "a", "e", "i", "o", "u", "y")
CODAS = ("ch", "ng", "nh", "c", "m", "n", "p", "t")
VI_SYLLABLE = re.compile(f"(?:{'|'.join(ONSETS)})?(?:{'|'.join(NUCLEI)})(?:{'|'.join(CODAS)})?")


def is_vi_syllable(tok: str) -> bool:
    """True khi `tok` là một âm tiết tiếng Việt không dấu hợp lệ."""
    return VI_SYLLABLE.fullmatch(tok) is not None


# ---------- của buổi này ----------

_SPLIT = re.compile(r"[,;:()\[\]!?\n]|\.(?=\s|$)")  # dấu ngắt; dấu chấm chỉ ngắt ở cuối câu (Node.js còn nguyên)
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9.+#/_-]*[A-Za-z0-9+#]")  # tối thiểu 2 ký tự: token 1 ký tự bị bỏ
_SPECIAL = frozenset(".+#/_-")
_MAX_PHRASE = 3  # 2-3 token liền nhau thành một cụm; dài hơn thì từng token
_IMPORT = re.compile(r"^[ \t]*import[ \t]+([^\n#;]+)", re.M)
_FROM = re.compile(r"^[ \t]*from[ \t]+([A-Za-z_]\w*)[\w.]*[ \t]+import\b", re.M)  # `from . import` (tương đối) bị bỏ
_MODULE = re.compile(r"[A-Za-z_]\w*")


def _is_term(tok: str) -> bool:
    """Token ASCII đáng là thuật ngữ: có chữ hoa, chữ số hoặc `.+#/_-`, hay chữ thường không phải âm tiết Việt."""
    if _TOKEN.fullmatch(tok) is None:
        return False
    if any(c.isupper() or c.isdigit() or c in _SPECIAL for c in tok):
        return True
    return not is_vi_syllable(tok)


def extract_terms(text: str) -> list[str]:
    """Thuật ngữ và cụm thuật ngữ trong chữ tự do (JD, CV, câu hỏi, đề bài), theo thứ tự xuất hiện.

    Token không phải thuật ngữ (chữ có dấu, từ Việt không dấu, 1 ký tự, số trần) ngắt dãy. Trùng (không phân biệt hoa
    thường) giữ cách viết đầu.
    """
    out: list[str] = []
    for seg in _SPLIT.split(text or ""):
        run: list[str] = []

        def flush() -> None:
            if 2 <= len(run) <= _MAX_PHRASE:
                out.append(" ".join(run))
            else:
                out.extend(run)
            run.clear()

        parts = re.split(r"(\s+)", seg.strip())  # chữ, dấu cách, chữ, ...
        for i in range(0, len(parts), 2):
            tok = parts[i]
            if not _is_term(tok):
                flush()
            elif run and parts[i - 1] != " ":  # cách nhau nhiều hơn một dấu cách (hay tab): không liền nhau
                flush()
                run.append(tok)
            else:
                run.append(tok)
        flush()
    return _dedupe(out)


def _dedupe(terms: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for t in terms:
        if t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def _modules(code: str) -> list[str]:
    """Module đứng đầu của mỗi `import x.y as z, w` và `from x.y import ...` (theo thứ tự dòng)."""
    found: list[tuple[int, str]] = []
    for m in _IMPORT.finditer(code):
        for item in m.group(1).split(","):
            mod = _MODULE.match(item.strip())
            if mod:
                found.append((m.start(), mod.group()))
    found += [(m.start(), m.group(1)) for m in _FROM.finditer(code)]
    return [mod for _, mod in sorted(found, key=lambda f: f[0]) if len(mod) >= 2]


def _problem_terms(assignment: AssignmentContract) -> list[str]:
    """Phần đề bài: tên hàm (trừ mặc định "solution"), module import, rồi chữ của tiêu đề và đề."""
    out: list[str] = []
    for p in assignment.problems:
        if p.function_name and p.function_name != "solution":
            out.append(p.function_name)
        for code in (p.starter_code, *p.starter_files.values()):
            out += _modules(code)
        out += extract_terms(f"{p.title}\n{p.statement}")
    return out


_KIND_ORDER = {"core": 0, "jd_gap": 1, "verify_cv": 2}


def _plan_terms(plan: PlanContract) -> list[str]:
    skills = sorted(plan.jd_skills, key=lambda s: _KIND_ORDER.get(getattr(s.kind, "value", s.kind), 3))  # ổn định
    names = [s.name for s in skills] + [e.name for e in plan.skill_evidence]
    out: list[str] = []
    for name in names:
        name = name.strip()
        if name.isascii():  # tên toàn ASCII giữ nguyên, kể cả chữ thường ("sql")
            if name:
                out.append(name)
        else:
            out += extract_terms(name)
    return out


def build_vocabulary(*, jd: str, cv: str, plan: PlanContract | None = None,
                     assignment: AssignmentContract | None = None, phase: Literal["qa", "coding"] = "qa",
                     max_terms: int = MAX_TERMS) -> list[str]:
    """Từ vựng của buổi, đã khử trùng và cắt còn `max_terms`.

    Thứ tự `qa`: kỹ năng của kế hoạch (core, jd_gap, verify_cv) và bằng chứng CV, CV, JD, câu hỏi Q&A, đề bài.
    `coding`: phần đề bài lên đầu rồi đến thứ tự trên (Claude chọn: làm mới khi sang phần làm bài).
    """
    head: list[str] = []
    if plan is not None:
        head += _plan_terms(plan)
    head += extract_terms(cv) + extract_terms(jd)
    if assignment is not None:
        for q in assignment.qa_questions:
            head += extract_terms(q.text)
    problem = _problem_terms(assignment) if assignment is not None else []
    ordered = problem + head if phase == "coding" else head + problem
    return _dedupe(ordered)[:max_terms]
