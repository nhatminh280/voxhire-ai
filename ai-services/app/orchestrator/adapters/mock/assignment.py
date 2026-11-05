"""Mock Assignment Agent: material from a tiny fixed bank (no LLM).

Each attempt picks different items (#27: a reschedule after a partial session
gets new material). The real bank with verified tests comes later (I12).
"""

from __future__ import annotations

from collections import Counter

from app.contracts import (
    AssignmentContract,
    AssignmentDirective,
    CodingMode,
    CodingProblem,
    Difficulty,
    InterviewRequest,
    PlanContract,
    QaPurpose,
    QaQuestion,
    QuizQuestion,
    SkillKind,
)

_DSA = {
    Difficulty.easy: [("Đếm ký tự", "Viết hàm đếm số lần xuất hiện của mỗi ký tự trong chuỗi."),
                      ("Đảo từ", "Viết hàm đảo ngược thứ tự các từ trong câu.")],
    Difficulty.medium: [("Hai số có tổng", "Trả về chỉ số hai phần tử có tổng bằng target."),
                        ("Gộp khoảng", "Gộp các khoảng [a, b] chồng lên nhau.")],
    Difficulty.hard: [("LRU cache", "Cài đặt cache LRU với get/put O(1)."),
                      ("Phòng họp", "Tìm số phòng họp tối thiểu cho danh sách cuộc họp.")],
}
_PROJECTS = {
    Difficulty.easy: [("Đọc cấu hình", "Viết module đọc file cấu hình và báo lỗi rõ ràng."),
                      ("Ghi log", "Thêm log có cấp độ cho một script có sẵn.")],
    Difficulty.medium: [("API ghi chú", "Dựng API thêm/sửa/xoá ghi chú, có kiểm tra dữ liệu vào."),
                        ("Nhập CSV", "Viết lệnh nhập file CSV vào bảng, bỏ qua dòng lỗi và báo cáo.")],
    Difficulty.hard: [("Hàng đợi việc", "Dựng hàng đợi việc có thử lại khi lỗi và giới hạn đồng thời."),
                      ("Cache API", "Thêm lớp cache cho API chậm, có hết hạn và xoá khi dữ liệu đổi.")],
}


class MockAssignment:
    def assign(self, request: InterviewRequest, plan: PlanContract,
               directive: AssignmentDirective, attempt: int) -> AssignmentContract:
        skills = [s.name for s in plan.jd_skills]
        quiz = [
            QuizQuestion(prompt=f"[{skills[i % len(skills)]}] Câu {i + 1} (lần {attempt})",
                         options=["A", "B", "C", "D"], answer="A", skill=skills[i % len(skills)])
            for i in range(directive.quiz_count)
        ]
        qa: list[QaQuestion] = []
        for s in plan.jd_skills:
            qa.append(QaQuestion(skill=s.name, text=f"Bạn đã dùng {s.name} để giải quyết vấn đề gì, và vì sao chọn nó?"))
            if s.kind == SkillKind.verify_cv:
                qa.append(QaQuestion(skill=s.name, purpose=QaPurpose.check,
                                     text=f"CV ghi bạn biết {s.name}: bạn kể một lỗi khó từng gặp với nó?"))
            elif s.kind == SkillKind.jd_gap:
                qa.append(QaQuestion(skill=s.name, purpose=QaPurpose.check,
                                     text=f"JD cần {s.name} mà CV chưa nhắc: bạn đã dùng nó chưa?"))
        project = directive.coding_mode == CodingMode.project
        bank = _PROJECTS if project else _DSA
        need = Counter(p.difficulty for p in directive.problems)
        used: Counter = Counter()
        problems: list[CodingProblem] = []
        for spec in directive.problems:
            options = bank[spec.difficulty]
            k = ((attempt - 1) * need[spec.difficulty] + used[spec.difficulty]) % len(options)
            used[spec.difficulty] += 1
            title, statement = options[k]
            if attempt > 1:
                title = f"{title} (lần {attempt})"
            problems.append(CodingProblem(
                title=title, difficulty=spec.difficulty, statement=statement,
                starter_files={"main.py": "# viết code ở đây\n"} if project else {},
            ))
        return AssignmentContract(quiz=quiz, qa_questions=qa, problems=problems,
                                  summary=f"Đề mock, lần {attempt}", source="mock-assignment")
