# Đợt 3a-2: kết quả giả lập trước/sau (07/11/2026)

Câu hỏi cần trả lời: thay đổi D4/D5 có làm agent **bớt chuyển câu khi ứng viên chưa trả lời**, mà **không giữ nhầm** câu trả lời tốt hay không.

## Cách đo
- **Bộ giả lập:** `ai-services/evaluation/qa_flow/` (`run.py`, `cases.json`). Mỗi ca dựng lại đúng một điểm quyết định trong phần hỏi đáp, rồi cho `LiveInterview` thật quyết một lượt, với prompt **v7** (bản live) và client dựng giống `live_session_ports()`.
- **Hai bản code chạy cùng `run.py` và `cases.json`:**
  - **cũ** = `999d0e9` (trước D4/D5);
  - **mới** = `b05fc1c` (D4/D5 cùng dòng prompt Q3).
- **Model:** `google/gemma-4-31b-it`, là model phỏng vấn đang chạy live, gọi qua OpenRouter. Ở bản mới có 1 lượt rơi sang model dự phòng `minimax/minimax-m3`, đúng cơ chế thử lại hiện có.
- **Số lượng:** 20 ca × 5 lần mỗi bản. Chi phí: cũ 0,018 USD, mới 0,024 USD.
- **Nhãn mong đợi:**
  - `hold`: không được chuyển câu ở lượt này. Có 16 ca, chia làm 3 nhóm: không có nội dung (6), hỏi lại (4, trong đó 2 câu thật của buổi 07/11), dài nhưng lạc đề (6).
  - `move_ok`: trả lời tốt khi đã hết quota, được phép chuyển (4 ca).

## Kết quả

### Theo quota câu hỏi tiếp đã dùng
| Quota | Ai quyết | Chuyển câu oan, **cũ** | Chuyển câu oan, **mới** | Giữ nhầm, cũ / mới |
|---|---|---|---|---|
| 1/2 (10 ca `hold`) | model | 0/50 (0%) | 0/50 (0%) | không áp dụng |
| 2/2 (6 ca `hold`, 4 ca `move_ok`) | code (ở bản mới có thêm 1 ca do model quyết, xem dưới) | **30/30 (100%)** | **10/30 (33%)** | 0/20 / 0/20 |

### Theo nhóm, ở quota 2/2
| Nhóm | Cũ | Mới |
|---|---|---|
| Hỏi lại | 10/10 bị chuyển câu oan | **0/10**. Lượt giải thích được miễn quota, nên model được hỏi (ca `ab2` là câu thật 07/11) hoặc agent nhắc lại câu hỏi |
| Không có nội dung | 10/10 bị chuyển câu oan | **0/10**. Agent nhắc lại câu hỏi một lần (`answer_reask`) |
| Dài nhưng lạc đề | 10/10 bị chuyển câu oan | 10/10, **không đổi** (giới hạn đã biết) |
| Trả lời tốt (`move_ok`) | 0/20 bị giữ nhầm | **0/20** bị giữ nhầm |

**Tổng:** chuyển câu oan giảm từ **30/80 (38%)** xuống **10/80 (12%)**. Giữ nhầm vẫn là **0/20**. Không có lỗi.

## Đọc kết quả thế nào
1. **Cải thiện nằm ở phần code**, đúng nơi gây ra lỗi buổi 07/11. Ứng viên hỏi lại, hay chưa nói được gì, thì không còn bị chuyển câu chỉ vì đã hết quota.
2. **Ở quota 1/2, model không chọn `next` ở cả hai bản** (0/50). Vì thế giả lập **không đo được tác dụng của dòng prompt Q3**. Nó cũng không tái hiện được lần "data file" của buổi 07/11. Ở buổi đó, ứng viên đã nói hai lượt dài trước khi trả lời "data file". Tổng nội dung vượt 12 chữ nên **Q2 không chặn được đúng ca đó**. Ca đó chỉ dựa vào dòng prompt Q3, mà dòng này chưa được đo. Ở quota 1/2 có một lượt của bản mới được giữ lại qua đường dự phòng: guard chặn cả hai bản nháp, rồi Q2 nhắc lại câu hỏi. Lượt đó do code quyết, không phải model.
3. **Câu trả lời dài mà lạc đề, khi đã hết quota, vẫn bị chuyển câu ở cả hai bản.** Ở bước đó code tự chuyển câu, không hỏi model, và câu dài thì không bị đếm chữ chặn. Muốn sửa phần này cần một bước đánh giá "có đúng trọng tâm không", ví dụ một lời gọi LLM nhỏ, hoặc hỏi model trước khi tự chuyển. Phần này chưa nằm trong đợt này.
4. **Độ trễ:** câu nhắc lại là câu cố định, không gọi model (khoảng 0 s). Các lượt có gọi model mất trung bình 2–3 s ở cả hai bản.

## Giới hạn
- Chỉ đo một model, với các ca tự soạn (trừ 3 câu thật của buổi 07/11), mỗi ca 5 lần.
- Ở quota 2/2, kết quả do code quyết nên lần nào cũng giống nhau. Chạy 5 lần không thêm thông tin, chỉ để bảng có cùng mẫu số.
- Ngữ cảnh giả lập gần giống live nhưng không trùng từng byte: thiếu `skill_evidence`, hạn giờ cố định 10 phút.
- Không dùng để so với các vòng benchmark khác.

Kết quả từng lượt, kèm lời model, nằm trong `ai-services/evaluation/qa_flow/out/results-{old,new}.json` (bị gitignore, chỉ có trên máy này).

## Chạy lại trên bản cuối `59dcb30`
Bản cuối có thêm các sửa sau review: `lower` được tính là cơ hội của D4; im lặng sau cơ hội đó thì nhắc trước; hỏi lại sau cơ hội đó thì không bị trừ điểm; xin gợi ý không còn lặp vô hạn. Chạy lại 20 ca × 5 lần (0,024 USD), số liệu **giống hệt** bản `b05fc1c`:
- chuyển câu oan 10/80 (12%), chỉ còn ở nhóm "dài nhưng lạc đề" khi quota 2/2;
- giữ nhầm 0/20;
- không có lỗi.

Các sửa này nằm ở lượt **sau** cơ hội, mà giả lập chỉ đo một lượt, nên số liệu không đổi là điều đã đoán trước.

## Đợt 3a-3: sửa sau buổi chạy thật f2032b32 (07/11)
Plan: `spec-plan-sua-sau-chay-thu-2.md`. Code từ `ac29568` tới `c596c07`.

**Cách đo:** cùng `run.py` và model (`gemma-4-31b-it`, prompt v7). 22 ca, gồm 2 ca mới lấy từ buổi f2032b32: `ab5` ("nhắc lại câu hỏi" sau cơ hội) và `ab6` ("… là gì?", model đáp bằng `lower`, rồi ứng viên trả lời mỏng). Mỗi ca chạy 5 lần. Hai bản code đem so:
- **trước:** `e75aea3`, bản cuối của Đợt 3a-2, chạy với `cases.json` mới;
- **sau:** `05bdb1f`.

Chi phí khoảng 0,05 USD.

| | Trước (`e75aea3`) | Sau (`05bdb1f`) |
|---|---|---|
| Chuyển câu khi ứng viên chưa trả lời | 15/90 (17%) | **10/90 (11%)** |
| Giữ nhầm câu trả lời tốt | 0/20 | 0/20 |
| `ab6`: "là gì?", `lower` miễn phí, rồi trả lời mỏng | 5/5 bị chuyển câu (`no_answer`) | **0/5**, agent nhắc lại câu hỏi (`answer_reask`) |
| `ab5`: "nhắc lại câu hỏi" sau cơ hội, quota 1/2 | giữ 5/5 | giữ 5/5 |
| Lỗi | 0 | 0 |

**Đọc kết quả:**
- `ab5` không cho thấy khác biệt. Ở quota 1/2, model tự giữ câu hỏi ở cả hai bản. Ca hỏng ở buổi thật xảy ra khi quota đã đầy, và đường đó do code quyết định nên được kiểm bằng test đơn vị và kịch bản 28, không phải bằng giả lập.
- 10 ca còn bị chuyển câu đều là ca "dài nhưng lạc đề" ở quota 2/2, giới hạn đã biết từ Đợt 3a-2.
- Giả lập chạy trên `05bdb1f`, tức trước hai lần sửa sau review cuối:
  - `25d35e6`: hỏi lại trong khi còn lượt miễn phí thì luôn được model trả lời;
  - `c596c07`: thay đổi chỉ ở worker, giả lập không chạm tới.

  Sau `25d35e6`, ca `ab3` (quota 2/2, cơ hội chưa dùng, ứng viên hỏi lại) chuyển từ nhắc lại câu hỏi sang model trả lời. Cả hai cách đều được tính là "giữ câu hỏi", nên tỉ lệ không đổi.
- Phần worker (Task 3: phát lại câu đáp bị cắt bởi câu bịa, tiếng ho, hay lượt rỗng) không đo được bằng bộ giả lập này. Cần kiểm trong buổi chạy thật.

**Giới hạn:** chỉ một model; các ca đều tự soạn, trừ những câu lấy từ buổi thật. Kết quả không dùng để so với các vòng benchmark khác.
