# phần VI_SYLLABLE (ONSETS .. is_vi_syllable) chép từ evaluation/stt/score_sets.py @ f3e7c93; từ 20/11 NUCLEI ở đây có
# thêm nguyên âm đôi/ba không dấu (ie, uo, ieu, ...) nên đã khác score_sets.py: CV "Sinh vien nam cuoi, biet Python" từng
# cho ra thuật ngữ "vien", "biet", "cuoi" vì regex không biết các nguyên âm đôi này.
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
NUCLEI = ("ieu", "yeu", "oai", "oay", "uay", "uoi", "uou", "uya", "uye", "uyu",  # ba chữ: iêu yêu oai oay uay uôi ươu ...
          # bản không dấu của iê yê uô/ươ quê êu (Task 1, 20/11); "oo" (xoong) bỏ sau review cuối: boot/loop/root thành
          # âm tiết Việt
          "ie", "ye", "uo", "ue", "eu",
          "ai", "ao", "au", "ay", "eo", "ia", "iu", "oa", "oe", "oi", "ua", "ui", "uy", "a", "e", "i", "o", "u", "y")
CODAS = ("ch", "ng", "nh", "c", "m", "n", "p", "t")
VI_SYLLABLE = re.compile(f"(?:{'|'.join(ONSETS)})?(?:{'|'.join(NUCLEI)})(?:{'|'.join(CODAS)})?")


def is_vi_syllable(tok: str) -> bool:
    """True khi `tok` là một âm tiết tiếng Việt không dấu hợp lệ."""
    return VI_SYLLABLE.fullmatch(tok) is not None


# ---------- của buổi này ----------

# dấu ngắt; dấu chấm chỉ ngắt ở cuối câu (Node.js còn nguyên). `…"“”*`•|` thêm sau review Task 3 (markdown, dấu lửng)
_SPLIT = re.compile(r"[,;:()\[\]!?\n…\"“”*`•|]|\.(?=\s|$)")
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9.+#/_-]*[A-Za-z0-9+#]")  # tối thiểu 2 ký tự: token 1 ký tự bị bỏ
_SPECIAL = frozenset(".+#/_-")
_MAX_PHRASE = 3  # 2-3 token liền nhau thành một cụm; dài hơn thì từng token
_IMPORT = re.compile(r"^[ \t]*import[ \t]+([^\n#;]+)", re.M)
_FROM = re.compile(r"^[ \t]*from[ \t]+([A-Za-z_]\w*)[\w.]*[ \t]+import\b", re.M)  # `from . import` (tương đối) bị bỏ
_MODULE = re.compile(r"[A-Za-z_]\w*")


# (Claude chọn) từ chức năng tiếng Anh: JD tiếng Anh không để chúng chiếm chỗ của thuật ngữ. Chỉ bỏ khi không viết
# hoa toàn bộ (IT, OR, AS còn nguyên); không có từ nào trong đây là tên công nghệ.
STOPWORDS = frozenset("""
a an the and or but nor of to in on at by for from with without into onto over under about as is are was were be been
being am do does did have has had will would can could should may might must shall we you he she it they our your their
its this that these those who whom which what when where why how not no if than then so such also both each any all
other more most some one least well very just only per via etc
""".split())


# Tên công nghệ viết hoa chữ đầu mà trùng âm tiết Việt không dấu ("Go" = "gỏ", "Git" = "gít", "Vue" = "vuê"): luôn là
# thuật ngữ, không xét hàng xóm. (Claude chọn: thêm "Git", "Vue" ngoài "Go" của brief.)
TECH_TITLE_ALLOW = frozenset({"Go", "Git", "Vue"})


def _is_weak(tok: str) -> bool:
    """Chữ chỉ hoa chữ đầu mà phần còn lại là âm tiết Việt không dấu ("Sinh", "Bun", "Root"): có thể là chữ đầu câu
    tiếng Việt, có thể là tên công nghệ; `_neighbour_is_vi` quyết định."""
    return (tok.isalpha() and tok[:1].isupper() and tok[1:].islower() and tok not in TECH_TITLE_ALLOW
            and is_vi_syllable(tok.lower()))


def _neighbour_is_vi(tok: str) -> bool:
    """Hàng xóm cho thấy câu đang là tiếng Việt không dấu: chữ thường là âm tiết Việt, hoặc một chữ yếu khác."""
    return _is_weak(tok) or (tok.isascii() and tok.isalpha() and tok.islower() and is_vi_syllable(tok))


def _is_term(tok: str) -> bool:
    """Token ASCII đáng là thuật ngữ: có chữ hoa, chữ số hoặc `.+#/_-`, hay chữ thường không phải âm tiết Việt.

    Chữ yếu (`_is_weak`) qua đây; `extract_terms` loại nó khi hàng xóm cùng đoạn là tiếng Việt không dấu.
    """
    if _TOKEN.fullmatch(tok) is None:
        return False
    if tok.lower() in STOPWORDS and not tok.isupper():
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
            near = [parts[j] for j in (i - 2, i + 2) if 0 <= j < len(parts)]  # hàng xóm cách một dấu cách
            if not _is_term(tok) or (_is_weak(tok) and any(_neighbour_is_vi(n) for n in near)):
                flush()
            elif run and parts[i - 1] != " ":  # cách nhau nhiều hơn một dấu cách (hay tab): không liền nhau
                flush()
                run.append(tok)
            else:
                run.append(tok)
        flush()
    return _dedupe(out)


def _is_strong(term: str) -> bool:
    """Có chữ hoa, chữ số hoặc `.+#/_-` (ở token nào của cụm): khó là từ thường của câu."""
    return any(c.isupper() or c.isdigit() or c in _SPECIAL for c in term)


def _ordered_terms(text: str) -> list[str]:
    """`extract_terms` của một nguồn chữ tự do, thuật ngữ "mạnh" trước chữ thường thuần, giữ thứ tự xuất hiện trong
    từng nhóm (Claude chọn, review Task 3: JD tiếng Anh đầy chữ thường, không để chúng đẩy Docker ra khỏi trần)."""
    terms = extract_terms(text)
    return [t for t in terms if _is_strong(t)] + [t for t in terms if not _is_strong(t)]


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
        out += _ordered_terms(f"{p.title}\n{p.statement}")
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

    Mỗi nguồn chữ tự do (CV, JD, câu hỏi, đề) xếp thuật ngữ có chữ hoa/chữ số/`.+#/_-` trước chữ thường thuần.
    Thứ tự `qa`: kỹ năng của kế hoạch (core, jd_gap, verify_cv) và bằng chứng CV, CV, JD, câu hỏi Q&A, đề bài.
    `coding`: phần đề bài lên đầu rồi đến thứ tự trên (Claude chọn: làm mới khi sang phần làm bài).
    """
    head: list[str] = []
    if plan is not None:
        head += _plan_terms(plan)
    head += _ordered_terms(cv) + _ordered_terms(jd)
    if assignment is not None:
        for q in assignment.qa_questions:
            head += _ordered_terms(q.text)
    problem = _problem_terms(assignment) if assignment is not None else []
    ordered = problem + head if phase == "coding" else head + problem
    return _dedupe(ordered)[:max_terms]
