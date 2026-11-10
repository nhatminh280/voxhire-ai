# phần ascii_candidates (ONSETS .. _kept) chép từ evaluation/stt/score_sets.py @ af706e4, không sửa logic
"""Dòng đo của lớp sửa lỗi ASR: bộ câu ghi âm, tech-test, từ vựng mô phỏng."""
import hashlib
import json
import random
import re
import sys
from pathlib import Path
from typing import Literal

from metrics import compact, normalize

ASR_FIX_DIR = Path(__file__).resolve().parent
AI_SERVICES = ASR_FIX_DIR.parents[1]
STT_DIR = ASR_FIX_DIR.parent / "stt"  # chỉ đọc
TECHTEST_AUDIO = STT_DIR / "data" / "techtest" / "clean"
KIT_ID = r"^(s\d{2}|l\d{2})$"
SPEAKER = r"^nguoi[1-9]$"
_KIT_ID, _SPEAKER = re.compile(KIT_ID), re.compile(SPEAKER)


def _jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def load_kit(kit_dir: Path) -> tuple[list[dict], dict[str, dict]]:
    """50 câu của kit (đúng thứ tự file) và 5 hồ sơ `{id: hồ sơ}`."""
    rows = _jsonl(Path(kit_dir) / "cau-ghi-am.jsonl")
    with open(Path(kit_dir) / "profiles.json", encoding="utf-8") as fh:
        profiles = {p["id"]: p for p in json.load(fh)}
    return rows, profiles


def _meta_rows(meta_path: Path) -> dict[str, dict]:
    """meta.jsonl của một người nói thành {id: dòng}; dòng hỏng bị bỏ, id trùng thì dòng sau thắng (như recorder)."""
    rows: dict[str, dict] = {}
    if not meta_path.exists():
        return rows
    for line in meta_path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and "id" in row:
            rows[row["id"]] = row
    return rows


def kit_rows(kit_dir: Path, data_dir: Path) -> list[dict]:
    """Dòng đo cho âm thanh đã ghi trong `data_dir/<nguoiN>/`.

    Cùng luật `recorder/core.py::recorded_ids`: có dòng trong meta.jsonl và file `file` tồn tại; thêm: id khớp
    KIT_ID và có trong kit. Thư mục không khớp SPEAKER bị bỏ. Sắp theo (người nói, mã câu).
    """
    kit, _ = load_kit(kit_dir)
    by_id = {r["id"]: r for r in kit}
    data_dir = Path(data_dir)
    out = []
    if not data_dir.is_dir():
        return out
    for sdir in sorted(p for p in data_dir.iterdir() if p.is_dir() and _SPEAKER.match(p.name)):
        for sid, meta in _meta_rows(sdir / "meta.jsonl").items():
            if not _KIT_ID.match(str(sid)) or sid not in by_id:
                continue
            audio = sdir / str(meta.get("file", ""))
            if not audio.is_file():
                continue
            k = by_id[sid]
            out.append({"id": f"{sdir.name}_{sid}", "speaker": sdir.name, "sentence": sid, "audio": str(audio),
                        "text": k["text"], "terms": list(k["terms"]), "kind": k["kind"], "profile": k["profile"],
                        "question": k.get("question", "")})
    return sorted(out, key=lambda r: (r["speaker"], r["sentence"]))


def kit_text_rows(kit_dir: Path) -> list[dict]:
    """Một dòng mỗi câu kit, không âm thanh (đo lớp sửa trên chữ đúng: phải không đổi gì)."""
    kit, _ = load_kit(kit_dir)
    return [{"id": k["id"], "speaker": None, "sentence": k["id"], "audio": None, "text": k["text"],
             "terms": list(k["terms"]), "kind": k["kind"], "profile": k["profile"], "question": k.get("question", "")}
            for k in kit]


def techtest_rows(stt_manifest: Path, labels_path: Path | None) -> list[dict]:
    """Dòng tech-test (âm thanh sạch). Nhãn `{"id","terms","checked"}`: chỉ nhãn đã soát (`checked` true) được dùng;
    câu không có nhãn thì `terms=[]`, `labelled=False`."""
    labels: dict[str, list[str]] = {}
    if labels_path is not None and Path(labels_path).exists():
        labels = {r["id"]: list(r["terms"]) for r in _jsonl(Path(labels_path)) if r.get("checked") is True}
    out = []
    for r in _jsonl(Path(stt_manifest)):
        out.append({"id": r["id"], "audio": str(TECHTEST_AUDIO / f"{r['id']}.wav"), "text": r["text"],
                    "duration_s": r.get("duration_s"), "terms": labels.get(r["id"], []),
                    "labelled": r["id"] in labels, "kind": "techtest", "profile": None, "question": ""})
    return out


# ---------- copied from evaluation/stt/score_sets.py (ASCII-term rule) ----------

# Unaccented Vietnamese syllable: [onset] nucleus [coda]. Longest onsets first so the alternation is greedy.
ONSETS = ("ngh", "gh", "kh", "nh", "ng", "ph", "th", "tr", "ch", "gi", "qu",
          "b", "c", "d", "g", "h", "k", "l", "m", "n", "p", "q", "r", "s", "t", "v", "x")
NUCLEI = ("ai", "ao", "au", "ay", "eo", "ia", "iu", "oa", "oe", "oi", "ua", "ui", "uy", "a", "e", "i", "o", "u", "y")
CODAS = ("ch", "ng", "nh", "c", "m", "n", "p", "t")
VI_SYLLABLE = re.compile(f"(?:{'|'.join(ONSETS)})?(?:{'|'.join(NUCLEI)})(?:{'|'.join(CODAS)})?")
FOREIGN_LETTERS = set("fjwz")  # not Vietnamese letters: a word holding one is kept whatever its shape
_ASCII_WORD = re.compile(r"[a-z0-9]*[a-z][a-z0-9]*")


def is_vi_syllable(tok: str) -> bool:
    """True when `tok` is a valid unaccented Vietnamese syllable."""
    return VI_SYLLABLE.fullmatch(tok) is not None


def _is_ascii_candidate(tok: str) -> bool:
    return _ASCII_WORD.fullmatch(tok) is not None


def _kept(tok: str) -> bool:
    """An ASCII candidate (rules a, b) that passes rule c."""
    return any(c.isdigit() or c in FOREIGN_LETTERS for c in tok) or not is_vi_syllable(tok)


# ---------- của bộ đo này ----------

def ascii_candidates(text: str) -> list[str]:
    """Ứng viên thuật ngữ trong câu theo luật ASCII của score_sets.py; các chữ được giữ liền nhau gộp thành một cụm."""
    out: list[str] = []
    run: list[str] = []
    for tok in normalize(text).split():
        if _is_ascii_candidate(tok) and _kept(tok):
            run.append(tok)
        elif run:
            out.append(" ".join(run))
            run = []
    if run:
        out.append(" ".join(run))
    return out


def sim_vocab(terms, pool, key: str, drop: float = 0.3, extra: int = 5) -> list[str]:
    """Từ vựng mô phỏng JD/CV: giữ round((1 - drop) * n) thuật ngữ đúng, thêm `extra` thuật ngữ thừa lấy từ pool - terms.

    Seed = sha256(key) nên cùng khoá cho cùng kết quả (không phụ thuộc thứ tự pool).
    """
    rng = random.Random(int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:8], "big"))
    terms = list(dict.fromkeys(terms))
    keep = sorted(rng.sample(range(len(terms)), round((1 - drop) * len(terms))))
    have = {compact(t) for t in terms}
    cand = sorted({p for p in pool if compact(p) not in have})
    vocab = [terms[i] for i in keep] + rng.sample(cand, min(extra, len(cand)))
    rng.shuffle(vocab)
    return vocab


def cv_text(cv_fields: dict) -> str:
    """CV như keo VoxHire ghép (`adapters/voxhire.py`): summary, skills nối ", ", experience, education, mỗi phần một dòng."""
    skills = ", ".join(str(x) for x in cv_fields.get("skills") or [] if str(x).strip())
    return "\n".join(t for t in (cv_fields.get("summary"), skills, cv_fields.get("experience"),
                                 cv_fields.get("education")) if t)


def vocab_for(row: dict, profiles: dict, pool, source: Literal["kit", "builder"] = "builder") -> list[str]:
    """Từ vựng của một dòng đo. Dòng kit (có hồ sơ): `builder` (mặc định) dựng bằng `app/asr_fix/vocab.py` từ
    JD + CV của hồ sơ, đúng đường chạy thật; `kit` lấy `vocabulary_realistic` viết tay. Tech-test (không có hồ sơ,
    không có JD/CV): mô phỏng từ nhãn (không nhãn thì từ ứng viên ASCII của câu), cho cả hai `source`."""
    if row.get("profile"):
        p = profiles[row["profile"]]
        if source == "builder":
            if str(AI_SERVICES) not in sys.path:  # chạy từ thư mục khác (script) vẫn import được app/
                sys.path.insert(0, str(AI_SERVICES))
            from app.asr_fix.vocab import build_vocabulary
            return build_vocabulary(jd=p["jd_text"], cv=cv_text(p["cv_fields"]))
        return list(p["vocabulary_realistic"])
    terms = row["terms"] if row.get("labelled") else ascii_candidates(row["text"])
    return sim_vocab(terms, pool, row["id"])
