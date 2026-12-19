"""The explanation text, built from the components and the verified evidence. No model writes it, so it always matches
the numbers. Languages: ``vi`` and ``en`` (the JD's)."""

from __future__ import annotations

from app.agents.ranking.models import Components, Explanation, SkillEvidence
from app.agents.ranking.scoring import NEAR_TIE

_T = {
    "en": {
        "interview": "interview", "oa": "online assessment", "cv_fit": "CV fit",
        "none": "no score yet", "missing": "missing: {}",
        "evidenced": "shown in the experience: {}", "listed_only": "only listed, no use shown: {}", "absent": "not in the CV: {}",
        "school": "top-school boost applied (+{})", "custom": "extra criterion shown in the CV (+{})",
        "oa_missing": "no online assessment score; its weight went to the other parts",
        "interview_missing": "no interview score yet",
        "cv_fit_missing": "the CV could not be read; its weight went to the other parts",
        "school_not_found": "school not found in the CV, so no school boost",
        "not_final_stage": "has not reached the final stage; listed after the others",
        "a_leads": "{who} leads on {part} ({x} vs {y})", "evidence": "{skill}: {who} shows it in the experience (\"{quote}\"), {other} {state}",
        "state_listed": "only lists it", "state_absent": "does not show it", "tie": "The gap is under {n} points: no clear winner.",
        "boost": "{who} gets the {kind} boost", "school_kind": "top-school", "custom_kind": "extra-criterion",
        "ahead": "{who} is ahead by {n} points overall.",
        "compared": "compared head to head with the closest CVs: won {won} of {made}",
        "tier_win": "{who} went through a later round than the other candidate, so {who} comes first.",
        "evidence_missing": "the skills and the extra criterion could not be read",
    },
    "vi": {
        "interview": "phỏng vấn", "oa": "bài đánh giá online", "cv_fit": "độ khớp CV",
        "none": "chưa có điểm", "missing": "thiếu: {}",
        "evidenced": "có dùng thật trong kinh nghiệm: {}", "listed_only": "chỉ liệt kê, chưa thấy dùng: {}", "absent": "không có trong CV: {}",
        "school": "đã cộng điểm trường top (+{})", "custom": "đã cộng tiêu chí thêm vì CV có bằng chứng (+{})",
        "oa_missing": "chưa có điểm bài đánh giá online; trọng số chia cho các phần còn lại",
        "interview_missing": "chưa có điểm phỏng vấn",
        "cv_fit_missing": "không đọc được CV; trọng số chia cho các phần còn lại",
        "school_not_found": "không tìm thấy trường trong CV nên không cộng điểm trường",
        "not_final_stage": "chưa tới vòng cuối; xếp sau các ứng viên khác",
        "a_leads": "{who} hơn ở phần {part} ({x} so với {y})", "evidence": "{skill}: {who} có dùng trong kinh nghiệm (\"{quote}\"), {other} {state}",
        "state_listed": "chỉ liệt kê", "state_absent": "không có", "tie": "Chênh lệch dưới {n} điểm: chưa có người rõ ràng hơn.",
        "boost": "{who} được cộng điểm {kind}", "school_kind": "trường top", "custom_kind": "tiêu chí thêm",
        "ahead": "{who} hơn {n} điểm tổng.",
        "compared": "so từng cặp với các CV sát nhất: thắng {won} trên {made} lượt",
        "tier_win": "{who} đã qua vòng sau hơn người kia, nên {who} đứng trước.",
        "evidence_missing": "không đọc được kỹ năng và tiêu chí thêm",
    },
}


def _t(lang: str) -> dict[str, str]:
    return _T["vi" if lang == "vi" else "en"]


def _pct(x: float | None) -> int | None:
    return None if x is None else round(100 * x)


def _skills_by_status(skills: list[SkillEvidence]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"evidenced": [], "listed_only": [], "absent": []}
    for s in skills:
        out[s.status].append(s.skill)
    return out


def explain_candidate(
    comp: Components, skills: list[SkillEvidence], flags: list[str], *, lang: str, boost_school: float, boost_custom: float,
    compared: tuple[float, int] | None = None, missing: list[str] | None = None,
) -> Explanation:
    t = _t(lang)
    parts = []
    for key in ("interview", "oa", "cv_fit"):
        v = _pct(getattr(comp, key))
        parts.append(f"{t[key]} {v}/100" if v is not None else f"{t[key]}: {t['none']}")
    by = _skills_by_status(skills)
    one = ", ".join(parts)
    if by["evidenced"]:
        one += "; " + t["evidenced"].format(", ".join(by["evidenced"]))
    if missing:
        one += "; " + t["missing"].format(", ".join(missing))
    details: list[str] = []
    for status in ("evidenced", "listed_only", "absent"):
        if by[status]:
            details.append(t[status].format(", ".join(by[status])))
    for s in skills:
        if s.status == "evidenced" and s.quote:
            details.append(f"{s.skill}: \"{s.quote}\"")
    if boost_school:
        details.append(t["school"].format(round(100 * boost_school, 1)))
    if boost_custom:
        details.append(t["custom"].format(round(100 * boost_custom, 1)))
    if compared:
        details.append(t["compared"].format(won=f"{compared[0]:g}", made=compared[1]))
    details += [t[f] for f in flags if f in t]
    return Explanation(one_line=one, details=details)


def compare_reasons(
    a: Components, b: Components, sa: list[SkillEvidence], sb: list[SkillEvidence], winner: str, gap_points: int, *,
    lang: str, tiers: tuple[int, int] = (0, 0), flags: tuple[list[str], list[str]] = ([], [])
) -> list[str]:
    t = _t(lang)
    reasons: list[str] = []
    if tiers[0] != tiers[1]:
        reasons.append(t["tier_win"].format(who=winner))
        for who, fl in (("A", flags[0]), ("B", flags[1])):
            reasons += [f"{who}: {t[f]}" for f in ("not_final_stage", "interview_missing") if f in fl]
    elif winner == "tie":
        reasons.append(t["tie"].format(n=round(100 * NEAR_TIE)))
    else:
        reasons.append(t["ahead"].format(who=winner, n=gap_points))
    for key in ("interview", "oa", "cv_fit"):
        x, y = getattr(a, key), getattr(b, key)
        if x is None or y is None or abs(x - y) < 0.05:
            continue
        who = "A" if x > y else "B"
        hi, lo = (x, y) if x > y else (y, x)
        reasons.append(t["a_leads"].format(who=who, part=t[key], x=_pct(hi), y=_pct(lo)))
    for who, comp in (("A", a), ("B", b)):
        if comp.school_boost:
            reasons.append(t["boost"].format(who=who, kind=t["school_kind"]))
        if comp.custom_boost:
            reasons.append(t["boost"].format(who=who, kind=t["custom_kind"]))
    ia, ib = {s.skill: s for s in sa}, {s.skill: s for s in sb}
    for skill in dict.fromkeys([*ia, *ib]):
        xa, xb = ia.get(skill), ib.get(skill)
        sta = xa.status if xa else None
        stb = xb.status if xb else None
        if sta == "evidenced" and stb != "evidenced" and xa is not None:
            other = t["state_listed"] if stb == "listed_only" else t["state_absent"]
            reasons.append(t["evidence"].format(skill=skill, who="A", quote=xa.quote, other="B", state=other))
        elif stb == "evidenced" and sta != "evidenced" and xb is not None:
            other = t["state_listed"] if sta == "listed_only" else t["state_absent"]
            reasons.append(t["evidence"].format(skill=skill, who="B", quote=xb.quote, other="A", state=other))
    return reasons
