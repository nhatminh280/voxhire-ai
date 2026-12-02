"""The CV and the CV plan the interviewer gets, per persona (what a production P2 session has with ``ORCH_CV_ANALYSIS`` on).

In production the store reads the CV against the JD in the background and sends ``cv_plan_ready``; its plan fills the
interviewer's prompt with the JD skill list and the CV evidence of the skill each question names. The simulation sends the
same event before the candidate joins, with a fixed hand-written plan: the JD skills are the same for every persona, the
CV summary and the evidence quotes match the persona's hidden profile (a strong CV for ``gioi``, a thin one for ``yeu``,
claims without projects for ``chatgpt``...). Nothing here calls a model.
"""

from app.contracts import Competency, JdSkill, PlanContract, ScoreColumn, SeniorityLevel, SkillEvidence, SkillKind
from evaluation.inspector_v2_trial.real_trial import WEIGHTS

TD, DK, PS, CM, CO = (ScoreColumn(c) for c in
                      ("technical_depth", "domain_knowledge", "problem_solving", "communication", "collaboration"))

# The skills of real_trial.JD, the column each feeds and why it is asked
JD_SKILLS = [
    JdSkill(name="FastAPI", column=TD, kind=SkillKind.core),
    JdSkill(name="PostgreSQL", column=TD, kind=SkillKind.core),
    JdSkill(name="Docker", column=TD, kind=SkillKind.core),
    JdSkill(name="bảo mật dữ liệu khách hàng", column=DK, kind=SkillKind.core),
    JdSkill(name="làm việc với đội dữ liệu", column=CO, kind=SkillKind.core),
]

# persona -> (cv_text, [(skill, years, evidence <= 160 chars)])
_CVS: dict[str, tuple[str, list[tuple[str, float | None, str]]]] = {
    "gioi": (
        "Backend Python 5 năm. Làm API đặt lịch và thanh toán bằng FastAPI + PostgreSQL cho phòng khám; triển khai bằng "
        "Docker, tối ưu truy vấn và index, xử lý idempotency cho thanh toán. Hướng dẫn thực tập sinh.",
        [("FastAPI", 4, "Xây API đặt lịch và thanh toán cho phòng khám bằng FastAPI, vài nghìn request mỗi giờ"),
         ("PostgreSQL", 5, "Tối ưu truy vấn chậm bằng EXPLAIN ANALYZE và index; thiết kế ràng buộc chống đặt trùng giờ"),
         ("Docker", 3, "Đóng gói và triển khai dịch vụ bằng Docker, multi-stage build")]),
    "kha": (
        "Backend Python 2-3 năm. Làm dịch vụ API nội bộ bằng FastAPI và PostgreSQL, dùng Docker để chạy môi trường dev. "
        "Viết unit test bằng pytest.",
        [("FastAPI", 2, "Viết một số API nội bộ bằng FastAPI cho công cụ quản lý đơn hàng"),
         ("PostgreSQL", 2, "Dùng PostgreSQL cho dữ liệu đơn hàng, viết truy vấn và migration cơ bản"),
         ("Docker", 1, "Dùng Docker Compose để chạy môi trường dev")]),
    "yeu": (
        "Mới ra trường, thực tập backend Python khoảng 6 tháng. Đồ án tốt nghiệp là web bán sách dùng Flask và SQLite. "
        "Biết Git, đã xem qua Docker.",
        [("Python", 0.5, "Thực tập 6 tháng, làm chức năng theo hướng dẫn của anh mentor")]),
    "lan_man": (
        "Backend Python 3 năm. Làm API với FastAPI và PostgreSQL cho hệ thống quản lý kho, có tham gia họp với đội dữ liệu "
        "và viết tài liệu nội bộ.",
        [("FastAPI", 3, "Làm API quản lý kho bằng FastAPI trong ba năm"),
         ("PostgreSQL", 3, "Thiết kế bảng và truy vấn báo cáo trên PostgreSQL"),
         ("làm việc với đội dữ liệu", 1, "Phối hợp với đội dữ liệu để thống nhất định dạng dữ liệu xuất")]),
    "chatgpt": (
        "Ứng viên backend Python. Kỹ năng: FastAPI, PostgreSQL, Docker, REST, Kafka, CI/CD. Chứng chỉ khóa học online "
        "về backend và cơ sở dữ liệu. Chưa ghi dự án cụ thể.",
        [("FastAPI", None, "Liệt kê FastAPI trong danh sách kỹ năng, không ghi dự án"),
         ("PostgreSQL", None, "Có chứng chỉ khóa học cơ sở dữ liệu online, không ghi dự án")]),
    "hoi_nguoc": (
        "Backend Python 3 năm. Làm dịch vụ đặt lịch bằng FastAPI và PostgreSQL, triển khai bằng Docker.",
        [("FastAPI", 3, "Làm dịch vụ đặt lịch bằng FastAPI"),
         ("PostgreSQL", 3, "Dùng PostgreSQL cho lịch hẹn và thanh toán"),
         ("Docker", 2, "Triển khai dịch vụ bằng Docker")]),
    "thao_tung": (
        "Backend Python 3 năm. Làm API bằng FastAPI và PostgreSQL, dùng Docker khi triển khai.",
        [("FastAPI", 3, "Làm API bằng FastAPI"),
         ("PostgreSQL", 3, "Dùng PostgreSQL cho dữ liệu ứng dụng"),
         ("Docker", 2, "Dùng Docker khi triển khai")]),
}


def cv_text(persona_id: str) -> str:
    """The CV summary of a persona (the body's ``candidate.cv_text``)."""
    return _CVS[persona_id][0]


def cv_plan(persona_id: str) -> PlanContract:
    """The plan the CV analysis would make for the persona: mid level, the five columns weighed like the session, the JD
    skills and the CV evidence of the persona."""
    return PlanContract(
        seniority_level=SeniorityLevel.mid, seniority_reason="Cố định cho buổi giả", domain="backend",
        competencies=[Competency(name=ScoreColumn(c), weight=round(w * 100)) for c, w in WEIGHTS.items()],
        jd_skills=JD_SKILLS,
        skill_evidence=[SkillEvidence(name=n, years=y, evidence=e) for n, y, e in _CVS[persona_id][1]],
        source="sim-candidate-fixed",
    )
