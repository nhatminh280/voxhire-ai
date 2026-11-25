# Đợt 3a: kết quả chạy thật 07/11/2026

Ứng viên là người dùng. Stack chạy bản `463539a`. LLM là `qwen/qwen3-14b` qua OpenRouter, STT là Groq `whisper-large-v3`.

## Các buổi
| Buổi | Đường | Ghi chú |
|---|---|---|
| `462bec50` | legacy | Lệnh bật stack thiếu `orchestrator` nên worker tự rơi về đường legacy. Đủ 5 đợt vi phạm thì kết thúc. `gaze_away` báo liên tục dù người dùng nhìn màn hình |
| `4b99cabe` | Orchestrator | Planning hỏng phần câu hỏi cả 2 lần nên plan dùng bộ câu dự phòng tiếng Anh. Người dùng thoát trước khi phỏng vấn |
| `6bcd61df` | Orchestrator | Chạy đủ: 6 câu hỏi đáp, 2 bài, kết thúc bình thường (9 phút) |

## Nghiệm thu R1–R7 (buổi `6bcd61df`)
| Mục | Kết quả | Bằng chứng |
|---|---|---|
| R1 câu hỏi từ plan | Đạt | "Phần hỏi đáp có 6 câu". Các câu đều lấy từ plan (Agentic RAG, tiếng Việt, HuggingFace, Transformer, vector DB, FastAPI) |
| R2 xin chuyển câu | **Không đạt** | STT nghe "chuyển câu" thành "Kiển câu" nên luật không bắt được. LLM (prompt v7, bản chạy live theo I30) chọn `next` và chuyển câu |
| R3 "không biết" | Đạt | "Em chưa tìm hiểu" thì agent đáp "Không sao, mình sang câu tiếp theo nhé." rồi hỏi câu chính kế |
| A8d hỏi lại | Đạt | Câu hỏi lại bị STT nghe sai, agent vẫn diễn đạt lại câu hỏi, không chuyển câu |
| R4 gộp mảnh | Đạt một phần | Lúc 18:49:35 gộp đúng (0,5 s). **Lỗi** lúc 18:54:30, chi tiết ở mục "Lỗi" |
| R5 câu cuối | Chưa kiểm | Câu cuối trả lời "Mình không biết". Bước C0 (hai mảnh) chưa làm |
| R6 đọc đề | Đạt | "Bài 1: Tính toán chỉ số đánh giá mô hình. Bạn cần viết hàm…". Không đọc ký hiệu markdown |
| R7 F5 | Chưa hợp lệ | Người dùng vào lại sau khoảng 90 s, phòng LiveKit đã đóng, đúng giới hạn đã biết. Lưu số đếm vào metadata chạy đúng từ 1 đến 5 |

Cập nhật 25/11 (luật KL): dòng R3 ở trên là hành vi lúc chạy thử; nay "không biết" lần đầu được khích lệ một lần, xem `docs/orchestrator/thiet-ke-khich-le-khi-khong-biet.md`.

## Lỗi
1. **R4: hạn gộp tính đến mảnh cuối.** Lúc 18:54:12 ứng viên nói chen ngay khi agent bắt đầu phát, rồi nói liền khoảng 20 s, có một chỗ ngừng. Hạn 10 s được tính đến lúc bắt đầu đoạn nói **cuối** (`_user_speaking_at` là lần "speaking" gần nhất), nên log ghi "continuation expired" và lượt được gửi riêng. Câu đáp bị cắt không được rút lại.
2. **R2: STT nghe sai làm trượt luật.** Thêm vào đó, prompt v7 (live) không cấm `next` khi ứng viên xin chuyển câu.
3. **Planning: JSON bị cắt.** Qwen3 suy nghĩ trước khi trả lời. Phần suy nghĩ chiếm 500–1250 token trong giới hạn `planning_max_tokens=1536`, nên câu trả lời có lúc không đủ chỗ. Chạy lại bước câu hỏi 5 lần với cùng JD/CV: 1 lần bị cắt (`finish=length`), 1 lần dùng 1525/1536 token. `evaluation_brief` có lần rỗng vì cùng nguyên nhân. Bước phân tích chỉ được 1100 token nên còn dễ hỏng hơn.
4. **R1 dùng nhầm plan dự phòng.** Plan dự phòng gồm các câu tiếng Anh "Walk me through concrete work of yours that shows your …". Backend ghi đè `source` thành `planning-agent`, nên glue không phân biệt được plan dự phòng với plan thật.
5. **STT bịa câu "Chào và hẹn gặp lại!"** mà không bị lọc.
6. Ngoài phạm vi đợt sửa này (ghi lại để làm sau):
   - Agent chuyển câu khi ứng viên đang hỏi lại, sau khi đã hết quota câu hỏi tiếp.
   - Ở phần làm bài, agent né câu hỏi làm rõ (có từ 02/11).
   - Đề ghi 4 số nhưng agent nói 3 số.
   - Một đoạn nói 20 s bị STT trả rỗng.
   - Câu đáp đã rút ("Được") vẫn nằm trong transcript.
   - `gaze_away` báo sai (FE).

## Số đo (buổi `6bcd61df`)
- **Agent trả lời** (từ lúc gửi lượt tới lúc đáp, câu do LLM viết): 1,7–7,0 s, đa số 2–3,7 s.
- **STT:** 0,4–0,9 s sau khi ngừng nói, có 2 lần vọt lên 4,7 s và 6,4 s.
- **STT nghe sai:**
  - RAG chatbot → "Ratchapop";
  - chuyển câu → "Kiển câu";
  - Transformer → "Travelman";
  - neural → "Neutral";
  - chunking → "chung kinh";
  - perceptron → "Peneron";
  - xác suất → "sát xuất".

Chỉ có một buổi, với một người nói, nên không dùng để so với các vòng khác.
