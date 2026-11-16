"""Điểm theo nhóm test: công thức nằm một chỗ ở judge."""
import math
from fractions import Fraction

WEIGHTS = {"basic": 40, "edge": 35, "large": 25}


def group_counts(results: list[dict]) -> dict[str, dict]:
    """Đếm đạt / tổng theo `group`; test `status: "ran"` (không có expected) không tính."""
    groups: dict[str, dict] = {}
    for r in results:
        if r["status"] == "ran":
            continue
        g = groups.setdefault(r["group"], {"passed": 0, "total": 0})
        g["total"] += 1
        g["passed"] += r["status"] == "ok"
    return groups


def score(groups: dict[str, dict]) -> int | None:
    """0–100, làm tròn nửa lên; chỉ các nhóm có trong WEIGHTS và total > 0, chuẩn hoá theo tổng trọng số của chúng.

    Dùng Fraction để .5 đúng nghĩa không bị sai số số thực (57.49999999999999).
    """
    present = {g: c for g, c in groups.items() if g in WEIGHTS and c["total"] > 0}
    if not present:
        return None
    num = sum(Fraction(WEIGHTS[g] * c["passed"], c["total"]) for g, c in present.items())
    value = num / sum(WEIGHTS[g] for g in present) * 100
    return math.floor(value + Fraction(1, 2))
