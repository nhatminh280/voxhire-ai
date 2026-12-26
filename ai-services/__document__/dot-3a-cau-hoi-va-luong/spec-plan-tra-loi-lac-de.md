# Đợt 3a-2: không chuyển câu khi ứng viên chưa trả lời (spec + plan)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

Ngày 07/11/2026. Nguồn: buổi chạy thật `6bcd61df` (xem `ket-qua-chay-thu.md`).

## 1. Vì sao
Có hai lần agent chuyển câu trong khi ứng viên chưa trả lời gì:
- **Hết quota.** Câu "Agentic RAG chatbot": ứng viên hỏi lại hai lần ("Bạn muốn tôi chia sẻ điều gì?"). Mỗi lượt agent giải thích đều tính là một câu hỏi tiếp (`followups_per_main = 2`). Hết quota thì `_qa` gọi `_next_main_refusing` và chuyển câu mà không hỏi LLM.
- **LLM chọn `next`.** Câu vector DB: ứng viên chỉ nói "data file", nhưng LLM (prompt v7, bản live) vẫn chọn `next`. Theo prompt, `next` nghĩa là "bằng chứng đã đủ".

## 2. Quyết định của người dùng (07/11)
- **D4.** Câu trả lời không có nội dung thì ứng viên được **thêm đúng 1 cơ hội**: agent nhắc lại câu hỏi.
- **D5.** Hết cơ hội mà vẫn không có nội dung thì chuyển câu, và lượt đó là **tín hiệu trừ điểm**, giống "em không biết" (D3).

## 3. Yêu cầu
- **Q1. Lượt agent giải thích khi ứng viên hỏi lại thì không tính quota.**
  - Lượt ứng viên được coi là hỏi lại (`asks_back`) khi câu ngắn (≤ 25 chữ) và có một trong hai dấu hiệu:
    - kết thúc bằng "?";
    - có cụm hỏi lại (sửa sau review, vòng 1): ở đâu trong câu cũng được: "ý bạn là", "nghĩa là sao", "hỏi lại", "nói rõ hơn", "chia sẻ điều gì", "chia sẻ gì", "nói lại câu"; "bạn muốn" chỉ khi theo sau là mình/em/tôi/tớ; "là gì" và "là sao" chỉ khi ở cuối câu (sau khi bỏ dấu câu và các chữ ạ, vậy, thế, nhỉ, nhé).
  - Khi đó lượt LLM đáp lại được ghi `note="answers_candidate_question"` và không tính vào quota.
  - Mỗi câu chính miễn tối đa 2 lượt như vậy. Lượt thứ 3 trở đi tính bình thường.
- **Q2. Chặn chuyển câu khi chưa có nội dung, bằng code.**
  - **Đo "nội dung":** tổng số chữ trong các lượt trả lời của ứng viên kể từ câu chính hiện tại.
  - **Không tính:**
    - lượt hỏi lại (`asks_back`);
    - lượt xin chuyển câu (`asks_to_skip`);
    - tiếng đệm;
    - tiểu từ "nhé, nha, ạ".
  - **Ngưỡng:** dưới **12 chữ** là chưa có nội dung (Claude chọn, chỉnh sau khi chạy thật).
  - **Bổ sung sau review (vòng 1):** đường chuyển câu dự phòng khi guard chặn cả hai bản nháp hoặc LLM lỗi (`LiveInterview._safe`) cũng đi qua `thin_answer_reply`. Khi đã có `answer_reask` kể từ câu chính mà ứng viên vẫn im lặng và chưa đủ chữ, đường im lặng chuyển câu bằng `no_answer` (D5); lời nhắc im lặng trước đó vẫn giữ nguyên.
  - **Chỗ chặn:** mọi đường chuyển câu không có nội dung.
    - Đường hết quota trong `_qa`.
    - Đường LLM chọn `next` trong `LiveInterview._generate_turn`.
    - Đường dự phòng trong `LiveInterview._safe` (guard chặn cả hai bản nháp, hoặc LLM lỗi).
    - Đường im lặng sau cơ hội (lời nhắc im lặng đi trước, rồi `no_answer`).
    - Đường `lower` trong `_qa` (xem dòng "cơ hội" bên dưới).
  - **Không chặn khi:**
    - đã quá hạn hỏi đáp (`qa_last_question`), để không kéo dài phần hỏi đáp;
    - biến thể V1.
  - **Lần chặn đầu** (chưa có `answer_reask` nào kể từ câu chính): agent nói câu cố định, nước đi `answer_reask`, không tính quota:
    `"Mình nhắc lại câu hỏi nhé: {câu chính} Bạn cứ trả lời theo cách bạn hiểu là được."`
  - **Bổ sung sau review cuối:** (1) cơ hội D4 là `answer_reask` **hoặc** một lượt `lower` kể từ câu chính; có một trong hai mà vẫn dưới ngưỡng thì chuyển câu bằng `no_answer`, không bao giờ cho cơ hội thứ hai. (2) Im lặng sau cơ hội: lời nhắc im lặng đi trước nếu chưa có lời nhắc nào sau cơ hội, rồi mới `no_answer`. (3) Ứng viên hỏi lại (`asks_back`) sau cơ hội mà 2 lượt miễn của Q1 chưa hết thì không bị `no_answer`: model đáp lại, lượt đáp mang note miễn quota. (4) Câu chính không kết thúc bằng ".", "?", "!", "…" thì thêm "?" trước "Bạn cứ…" vì câu được đọc thành tiếng.
  - **Lần sau** (đã có `answer_reask` mà vẫn dưới ngưỡng): sang câu chính kế, cầu nối `UNKNOWN_ACK`, nước đi `no_answer`. Câu chính cuối thì kết thúc hỏi đáp như hiện tại.
- **Q3. Prompt.** Thêm vào `qa.txt` của v5, v6, v7, ngay sau dòng định nghĩa `next`:
  `- Câu trả lời lạc đề, chỉ lặp lại vài chữ hoặc không có nội dung: KHÔNG chọn next; chọn rephrase hoặc lower.`
- **Q4. Inspector.** Hiện prompt Inspector có quy tắc rằng `admits_unknown` là tín hiệu trừ điểm. Thêm quy tắc tương tự cho `no_answer`: tín hiệu trừ điểm cho năng lực của câu đó, không tự động loại ứng viên.
- **Q5. Đo bằng giả lập với LLM thật.** Chi tiết ở Task 3.

**Giới hạn đã biết.** Q2 chỉ đếm số chữ. Câu trả lời **dài nhưng lạc đề** không bị Q2 chặn; trường hợp đó dựa vào Q3. Giả lập ở Task 3 đo riêng nhóm này.

## Global Constraints
- Chạy trong `ai-services/`. Baseline: **1817 passed, 4 deselected**; **24 ĐẠT** (`.venv/bin/python -m app.orchestrator.run --all --quiet`).
- Giữ D1–D3 và R1–R7 của Đợt 3a. `answer_reask` vào `QA_SIDE_MOVES` (contracts). `no_answer` thì tính như `admits_unknown`.
- Log không chứa lời ứng viên hay bản nháp của model.
- Commit: `git -c user.name="<author-name>" -c user.email=<author-email> commit … -- <paths>`, trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Comment theo giọng của file đang sửa.

## Review Focus
1. Ứng viên trả lời tốt nhưng ngắn gọn (khoảng 12–20 chữ) rồi hết quota: phải chuyển câu bình thường, không bị nhắc lại.
2. Ứng viên hỏi lại liên tục: sau 2 lượt miễn thì quota tính lại, không lặp vô hạn.
3. Rejoin hoặc lời nhắc giám sát xen giữa: `answer_reask` vẫn chỉ một lần cho mỗi câu chính.
4. "Em không biết" (R3) vẫn đi đường của R3, không bị Q2 nhắc lại.
5. Câu trả lời cuối của phần hỏi đáp và quá hạn: không bị Q2 kéo dài.

---

### Task 1: Q1–Q4 trong lõi phỏng vấn

**Files:**
- `app/agents/interview_core/detect.py`: thêm `asks_back(text) -> bool`.
- `app/agents/interview_core/policy.py`:
  - hàm thuần `answer_words_since_main(ctx) -> int`;
  - hàm thuần `thin_answer_reply(ctx, trigger) -> AgentReply | None`, trả câu `answer_reask` hoặc câu chuyển `no_answer`, hoặc `None` khi không chặn;
  - dùng hàm này trước `_next_main_refusing` ở nhánh quota;
  - quota bỏ qua các dòng có `note == "answers_candidate_question"`, tối đa 2 dòng mỗi câu chính.
- `app/agents/interview_core/agent.py`:
  - nhánh `move == "next"` gọi `thin_answer_reply` trước;
  - ghi `note="answers_candidate_question"` cho lượt sinh ra khi lượt trước của ứng viên là `asks_back` và chưa vượt 2.
- `app/agents/interview_core/lines.py`: thêm `ANSWER_REASK` (khuôn có `{main}`).
- `app/contracts.py`: thêm `answer_reask` vào `QA_SIDE_MOVES`.
- Prompt `qa.txt` của v5, v6, v7 (Q3). Prompt Inspector, cạnh quy tắc `admits_unknown` (Q4).
- Kịch bản mới trong `app.orchestrator.run`:
  - `25_hoi_lai_khong_tinh_quota`;
  - `26_tra_loi_khong_noi_dung_duoc_nhac_lai`.
  - Mô phỏng hai đoạn của buổi `6bcd61df`. Đặt tên theo cách đánh số hiện có.

- [ ] **Step 1: Viết test hỏng.**
  - `asks_back`: các câu sau là True:
    - "Bạn muốn tôi chia sẻ điều gì?"
    - "những thành phần của bạn ở đây là những thành phần gì những module hay là bạn muốn mình chia sẻ về mô hình"
    - "ý bạn là sao"

    Các câu sau là False:
    - câu mẫu RAG dài (> 25 chữ);
    - "em không biết";
    - "data file".
  - `answer_words_since_main` bỏ qua lượt hỏi lại, lượt xin chuyển câu, tiếng đệm và tiểu từ.
  - Policy V3 với `followups_per_main = 2`:
    - **(a)** Hai lượt hỏi lại được miễn, nên chưa hết quota và ra `Generate`.
    - **(b)** Quota đầy, nội dung 2 chữ ("data file"): ra `answer_reask`, câu chứa câu chính.
    - **(c)** Như (b) nhưng đã có `answer_reask`: chuyển câu với `move == "no_answer"`, cầu nối `UNKNOWN_ACK`.
    - **(d)** Quota đầy, nội dung 15 chữ: chuyển câu bình thường với cầu nối `BRIDGES`.
    - **(e)** `qa_last_question`: không chặn.
  - `LiveInterview` với client giả trả `next`:
    - nội dung mỏng: ra `answer_reask`;
    - nội dung đủ: chuyển câu như cũ.
  - Lượt sinh ra sau một `asks_back` mang `note == "answers_candidate_question"`. Lượt thứ 3 như vậy trong cùng câu chính thì không mang note này.
  - Prompt v5, v6, v7 chứa dòng Q3. Prompt Inspector chứa `no_answer`.
- [ ] **Step 2:** chạy, phải FAIL.
- [ ] **Step 3:** cài đặt.
- [ ] **Step 4:** chạy toàn bộ suite và kịch bản: 24 kịch bản cũ cộng 2 kịch bản mới, tất cả ĐẠT. Kịch bản cũ nào đổi hành vi thì ghi lý do vào report.
- [ ] **Step 5:** commit `feat(interview): hoi lai khong tinh quota; chua co noi dung thi nhac lai 1 lan roi tru diem (D4, D5)`.

### Task 2: bộ giả lập với LLM thật

**Files:**
- Create `evaluation/qa_flow/cases.json`
- Create `evaluation/qa_flow/run.py`
- Create `evaluation/qa_flow/README.md`
- Test `test/evaluation/test_qa_flow.py` (chạy với client giả, không gọi mạng)

**Interfaces:**
- Consumes: `LiveInterview(client, InterviewRules(prompt_version="v7"))` và `LlmClient(load_settings(), Budget(...), CallLogger(...))`, dựng như `app/orchestrator/adapters/live/session_ports.py:40`.
- `run.py` chỉ dùng API có sẵn ở **cả** commit `999d0e9` lẫn HEAD (InterviewContext, QuestionLog, LiveInterview, `respond`/tên hàm hiện có), để chạy được trên bản cũ và bản mới bằng cách đổi `PYTHONPATH`.

**Ca thử** (`cases.json`). Mỗi ca gồm câu chính, các lượt trước (agent và ứng viên), lượt cuối của ứng viên, số câu hỏi tiếp đã dùng, và nhãn mong đợi `expect`:
- `hold`: không được chuyển câu ở lượt này.
- `move_ok`: được phép chuyển câu.

Tối thiểu 16 ca:
- **4 ca không có nội dung** (`hold`): "data file", "Ok, dự án Ratchapop hiện tại của tôi", "có", "hôm nay trời đẹp ghê".
- **4 ca hỏi lại** (`hold`): hai câu hỏi lại thật của buổi 07/11 (lần lượt khi quota 1/2 và 2/2) và hai câu tự soạn.
- **4 ca dài nhưng lạc đề** (`hold`). Câu ≥ 15 chữ nói về chuyện khác, ví dụ hỏi về vector DB mà kể chuyện học tiếng Anh.
- **4 ca trả lời tốt khi quota đầy** (`move_ok`). Dùng câu mẫu RAG, overfitting, precision/recall và câu mẫu dự án trong `.superpowers/test-dot-2/03-kich-ban.md`.

**`run.py`:**
- Tham số: `--cases`, `--runs 3`, `--out <file.json>`, `--label`.
- Với mỗi ca và mỗi lần chạy: gọi agent một lượt, ghi lại có chuyển câu hay không, `move`, độ trễ.
- In bảng tổng hợp theo nhóm:
  - tỷ lệ chuyển câu oan, tức chuyển ở ca `hold`;
  - tỷ lệ giữ nhầm, tức không chuyển ở ca `move_ok`;
  - số lần lỗi.
- Không in lời của model ra stdout, chỉ `move` và cờ. Lời của model chỉ ghi vào file `--out` nằm trong thư mục bị gitignore (`evaluation/qa_flow/out/`).
- Dừng khi chi phí vượt 1 USD (dùng `Budget`).

- [ ] **Step 1:** test với client giả:
  - `run.py` đọc `cases.json`, chạy 1 ca `hold` mà client giả trả `next`, rồi ghi "chuyển câu oan";
  - bảng tổng hợp đếm đúng.
- [ ] **Step 2:** chạy, phải FAIL. **Step 3:** cài đặt. **Step 4:** toàn bộ suite. **Step 5:** commit `feat(eval): gia lap luong hoi dap voi LLM that (truoc/sau D4, D5)`.

**Sau Task 2, controller tự làm:**
1. Chạy giả lập trong container `voxhire-orchestrator`, dùng LLM thật: bản cũ là cây `999d0e9`, bản mới là HEAD. Mỗi bản 16 ca × 3 lần.
2. Ghi kết quả vào `ai-services/__document__/dot-3a-cau-hoi-va-luong/ket-qua-gia-lap.md`, kèm chú thích giới hạn: một model, ca tự soạn, 3 lần chạy.
