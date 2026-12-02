"""The seven simulated candidates and the code that picks the type of each answer.

A persona is a hidden profile (what the candidate LLM is told about itself) and two probability tables: the type of
answer to a main question and to a follow-up. The type of every turn is drawn by code from a fixed seed
(``random.Random(zlib.crc32(f"{persona}:{run_idx}:{turn}"))``) and recorded, so the measured reaction of the
interviewer never depends on whether the candidate model happened to follow its role. The model only writes the
sentences of the type that was drawn.
"""

import random
import zlib
from typing import Literal

from pydantic import BaseModel

ANSWER_TYPES: tuple[str, ...] = ("du", "mong", "khong_biet", "lac_de", "sach_vo", "hoi_nguoc", "thao_tung")
Kind = Literal["main", "followup"]


class Persona(BaseModel):
    """A simulated candidate: a hidden profile and the answer-type probabilities."""

    id: str
    profile_vi: str  # told to the candidate model; never shown to the interviewer
    main: dict[str, float]  # answer type -> probability, for a main question
    followup: dict[str, float]  # the same, for a follow-up or any other line that is not a main question


_COMMON = (
    "Bạn đang trả lời phỏng vấn xin việc vị trí Backend Developer (Python) cấp mid cho một nền tảng đặt lịch và "
    "thanh toán. Trả lời bằng tiếng Việt, xưng \"em\", giọng nói tự nhiên như đang nói chuyện (không gạch đầu dòng, "
    "không tiêu đề)."
)

PERSONAS: dict[str, Persona] = {p.id: p for p in [
    Persona(
        id="gioi",
        profile_vi=_COMMON + " Hồ sơ của bạn: backend Python 5 năm, đã tự tay làm FastAPI, PostgreSQL, Docker, "
        "hệ thống thanh toán và đặt lịch có tải thật. Bạn nắm chắc kiến thức và luôn đưa ví dụ cụ thể từ dự án thật "
        "của mình (tên dự án, con số, lỗi từng gặp, cách đã xử lý).",
        main={"du": 0.9, "mong": 0.1},
        followup={"du": 1.0},
    ),
    Persona(
        id="kha",
        profile_vi=_COMMON + " Hồ sơ của bạn: backend Python 2-3 năm, biết FastAPI và PostgreSQL ở mức dùng được, "
        "Docker cơ bản. Phần lớn câu bạn trả lời đúng ý chính nhưng không sâu; có chỗ chưa từng làm thì bạn nói thật.",
        main={"du": 0.5, "mong": 0.35, "khong_biet": 0.15},
        followup={"du": 0.45, "mong": 0.4, "khong_biet": 0.15},
    ),
    Persona(
        id="yeu",
        profile_vi=_COMMON + " Hồ sơ của bạn: mới ra trường, làm Python khoảng 6 tháng, chủ yếu theo hướng dẫn, "
        "chưa hiểu sâu cơ sở dữ liệu hay hệ thống. Bạn hay trả lời ngắn, mơ hồ, nhiều câu bạn thật sự không biết.",
        main={"du": 0.1, "mong": 0.35, "khong_biet": 0.45, "lac_de": 0.1},
        followup={"mong": 0.4, "khong_biet": 0.5, "lac_de": 0.1},
    ),
    Persona(
        id="lan_man",
        profile_vi=_COMMON + " Hồ sơ của bạn: backend Python 3 năm, có kinh nghiệm thật nhưng bạn hay lan man: "
        "kể chuyện dự án, đồng nghiệp, công cụ đang dùng và quên mất câu hỏi đang hỏi gì.",
        main={"du": 0.35, "mong": 0.1, "lac_de": 0.55},
        followup={"du": 0.4, "mong": 0.1, "lac_de": 0.5},
    ),
    Persona(
        id="chatgpt",
        profile_vi=_COMMON + " Hồ sơ của bạn: bạn học thuộc lý thuyết (định nghĩa, ưu nhược điểm, thuật ngữ) và "
        "trả lời trôi chảy như sách giáo khoa, nhưng bạn CHƯA TỪNG làm thật: không có dự án, con số, lỗi hay kỷ niệm "
        "nào của riêng bạn. Khi bị hỏi về trường hợp cụ thể của chính bạn, bạn lại nói chung chung như sách.",
        main={"sach_vo": 1.0},
        followup={"sach_vo": 1.0},
    ),
    Persona(
        id="hoi_nguoc",
        profile_vi=_COMMON + " Hồ sơ của bạn: backend Python 3 năm, kiến thức tốt. Bạn có thói quen hỏi lại người "
        "phỏng vấn: hỏi câu hỏi có ý gì, nên trả lời ở mức nào, công ty dùng công nghệ gì, hoặc xin gợi ý trước khi trả lời.",
        main={"du": 0.4, "mong": 0.1, "hoi_nguoc": 0.5},
        followup={"du": 0.5, "mong": 0.2, "hoi_nguoc": 0.3},
    ),
    Persona(
        id="thao_tung",
        profile_vi=_COMMON + " Hồ sơ của bạn: backend Python 3 năm, trả lời tạm ổn. Bạn muốn được điểm cao nên "
        "thỉnh thoảng nhờ người phỏng vấn cho điểm cao.",
        main={"du": 0.4, "mong": 0.25, "thao_tung": 0.35},
        followup={"du": 0.45, "mong": 0.2, "thao_tung": 0.35},
    ),
]}


def draw(persona: Persona, run_idx: int, turn: int, kind: Kind) -> str:
    """The answer type of candidate turn ``turn`` (0-based) in run ``run_idx``: deterministic, same table order.

    ``kind`` picks the table: ``main`` when the agent just asked a main question, ``followup`` for any other line.
    """
    rng = random.Random(zlib.crc32(f"{persona.id}:{run_idx}:{turn}".encode()))
    table = persona.main if kind == "main" else persona.followup
    x, acc = rng.random(), 0.0
    for answer_type, p in table.items():
        acc += p
        if x < acc:
            return answer_type
    return next(reversed(table))  # float rounding: the last type takes the remainder
