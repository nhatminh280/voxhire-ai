# Lát 1: phần hỏi đáp bằng giọng thật đi qua Orchestrator (VoxHire)

> Viết 2026-10-27. Nguồn quyết định: trao đổi 2026-10-27 (7 câu chọn ở cuối file), `docs/HANDOFF.md` §2 MỚI NHẤT,
> plan bước 0 (`ai-services/__document__/lat-1/buoc-0-plan.md`). Code nằm ở `~/Desktop/VoxHire`, nhánh
> `feat/ai-orchestrator` (bước 0 xong: `55dcb10`, `c8e2b47`, đã push).

## 1. Ý định

Hiện VoxHire phỏng vấn bằng một LLM tự hỏi và tự quyết khi nào chuyển sang làm bài. Lát 1 thay "bộ não" đó bằng
Orchestrator của đồ án cho phần **hỏi đáp**: worker giọng nói chỉ còn là tai và miệng (nghe → gửi lời ứng viên cho
Orchestrator → đọc câu Orchestrator trả về). FSM quyết hỏi tiếp hay chuyển ý, đồng hồ, im lặng; Interview core sinh
câu hỏi; rào chặn câu ngớ ngẩn. Đây là lát đầu của việc thay dần phần AI của VoxHire (người dùng phụ trách toàn bộ
phần AI; hạn cả 3 lát: cuối tháng 11/2026).

**Thành công:** một buổi phỏng vấn tiếng Việt thật qua LiveKit, phần hỏi đáp do agent của đồ án hỏi (câu chính theo
kế hoạch, hỏi tiếp bám câu trả lời, nhắc khi im lặng, báo "câu cuối", rào bật), sau đó giao diện chuyển sang làm bài
và buổi kết thúc, VoxHire tạo báo cáo như hiện nay.

**Không làm ở lát 1:** quiz thật, sự kiện code (đồng bộ code, chạy test, nộp bài) vào Orchestrator, nhiều bài code,
Planning / Assignment / Inspector thật, Proctor (lát 2, 3). Không đổi flow cuối cùng (người dùng
sẽ chốt với team; tạm giữ flow của đồ án).

**Không được:** làm hỏng buổi tiếng Anh hay bất kỳ luồng nào của VoxHire đang chạy; sửa trên `main` của VoxHire;
đổi logic FSM / Interview core / rào (chỉ thêm code bao quanh và cấu hình), **trừ luật I32** (vào lại thì hỏi lại câu đang dở).

## 1b. Cách build (người dùng chốt 2026-10-27)

"Mình sẽ build và cho họ các requirement để họ refactor các luồng … không phá vỡ quá nhiều quy tắc mình bàn ở trong
orchestrator". Chọn "Lõi đúng luật + 1 adapter tạm":

1. **Lõi Orchestrator** giữ luật đồ án (thêm duy nhất I32).
2. **Tay chân** (server HTTP theo hợp đồng API, worker giọng nói) không biết gì về VoxHire.
3. **Keo VoxHire tạm** gom trong `app/orchestrator/adapters/voxhire.py` (bật bằng `ORCHESTRATOR_VOXHIRE_GLUE=1`); mỗi
   khối keo gắn một requirement cho team (B1, B3, B8, F2, F3, D3), team làm xong thì xoá keo, lõi không đổi.
   Hợp đồng API cho team: VoxHire `docs/orchestrator/hop-dong-api.md`.


## 2. Các phần

### 2.1 Orchestrator thành process riêng (mới)

- Module mới `ai-services/app/orchestrator/serve.py`, chạy `python -m app.orchestrator.serve` (cùng image
  `ai-services`, cổng riêng, mặc định 8002). Thêm service `orchestrator` vào `docker-compose.yml` (và
  `docker-compose.cpu.yml` nếu file đó định nghĩa ai-services) dùng chung image, lệnh khác, cần `OPENROUTER_API_KEY`
  và DSN Postgres.
- API (JSON):
  - `POST /sessions` — tạo buổi cho `interview_id` (thông tin tối thiểu từ worker: cấp, ngôn ngữ, CV / JD dạng chữ nếu
    có). Chạy FSM từ `start` tới khi chờ ứng viên (`scheduled`), dùng Planning / Assignment giả của đồ án. Trả trạng
    thái. Gọi lại với cùng `interview_id` thì trả buổi đã có (không tạo lại).
  - `POST /sessions/{interview_id}/events` — một sự kiện ngoài (`candidate_joined`, `precheck_result`,
    `part_submitted`, `candidate_spoke`, `candidate_left`, `tick`, …). Server đóng dấu thời gian thật (`ts = now`),
    chạy `Runner` (đồng bộ, trong thread) cho tới khi hết hàng đợi, rồi trả **danh sách hành động cho worker** (2.3) +
    trạng thái hiện tại.
  - `GET /sessions/{interview_id}` — trạng thái (để debug / health).
  - `GET /health`.
- Mỗi buổi một khoá: sự kiện của cùng buổi chạy tuần tự (lời ứng viên đang chờ LLM thì `tick` xếp hàng sau).
- Thời gian: đồng hồ thật của server; FSM vẫn thuần (giờ nằm trong sự kiện), không đổi.
- Biến thể V3 (có rào), prompt **v7** (người dùng chốt 2026-10-27, I30): mặc định `InterviewRules.prompt_version` vẫn là "v5", server truyền `InterviewRules(prompt_version="v7")`.
- Lớp LLM: `configs/llm.toml` như hiện nay (OpenRouter, gemma-4-31b-it, dự phòng minimax-m3, guard gemma).

### 2.2 Lưu trạng thái (mới)

- Bộ lưu checkpoint Postgres của LangGraph (`langgraph-checkpoint-postgres`, bản tương thích `langgraph==1.2.14`) vào
  Postgres sẵn có của VoxHire, **schema riêng** `orchestrator` (không đụng bảng backend). `graph.py` đã nhận
  checkpointer qua tham số; chỉ truyền bộ lưu khác.
- Orchestrator sập và bật lại: `Session.attach` mở lại buổi đang chạy, làm nốt bước dở (#30, đã có).
- Test không cần Postgres: dùng `MemorySaver` như hiện nay; một test tuỳ chọn (marker riêng) chạy với Postgres thật.

### 2.3 Hành động trả về cho worker (mới, là adapter cổng)

Server dịch hiệu ứng của FSM thành danh sách hành động có thứ tự:

| Hiệu ứng FSM | Hành động cho worker |
|---|---|
| `Say`, `PartIntro` (trừ phần quiz), câu agent của lượt (`AgentTurn` có chữ) | `{"say": "<câu>"}` |
| `PartIntro` của quiz (quiz đang tạm cho qua), `TimerWarning` (quyết định #9: không âm thanh; câu "câu cuối nhé" do agent tự nói) | không đọc *(Claude chọn, sau builder check)* |
| Trạng thái chuyển sang `in_coding` | `{"switch_mode": "code"}` (worker gọi API backend `switch-mode` sẵn có) |
| Trạng thái tới `evaluating` / kết thúc | `{"end": true}` (worker gọi `BackendClient.end_interview` sẵn có rồi đóng phiên) |
| `NotifyHr`, `WarnCandidate`, `CreateLink`… | không có hành động (ghi log); Notifier giả như hiện nay |

### 2.4 Worker giọng nói (sửa `ai-services/app/agents/interview/agent.py`)

- **Công tắc:** cấu hình trong `configs/ai-services.yml` / `app/config.py` của VoxHire: `orchestrator_url` và danh sách
  ngôn ngữ đi qua Orchestrator (mặc định `["vi"]`). Buổi có ngôn ngữ trong danh sách → đường Orchestrator; còn lại →
  luồng cũ, không đổi một dòng hành vi.
- **Đường Orchestrator:**
  - `AgentSession` không gắn LLM (giữ STT, TTS, VAD, turn detector); không dùng prompt / tool MCP của luồng cũ, không
    chạy `PacingClock` (FSM giữ đồng hồ). Mọi câu agent nói đến từ Orchestrator (kể cả lời chào: không phát lời chào
    cố định của luồng cũ để khỏi chào hai lần).
  - Khi bắt đầu: `POST /sessions`, rồi gửi `candidate_joined`, **tạm** `precheck_result` (đạt + đồng ý ghi hình) và
    **tạm** `part_submitted` cho quiz (giao diện chưa có quiz; lát 2 bỏ đoạn tạm này). FSM vào hỏi đáp và trả câu hỏi
    đầu.
  - Mỗi lượt ứng viên nói xong (bản chữ cuối cùng của lượt): `candidate_spoke` kèm chữ → thực hiện hành động trả về.
  - Vòng `tick` mỗi 1 giây trong suốt buổi → thực hiện hành động trả về (nhắc im lặng, báo giờ, hết giờ).
  - Ứng viên rời phòng hoặc tải lại trang: **tiếp tục chỗ dở trong 5'** (người dùng chốt lại 2026-10-27, thay lựa chọn
    "kết thúc như VoxHire" vì mô tả cũ sai: VoxHire hiện không kết thúc mà dispatch agent mới và phỏng vấn lại từ đầu).
    - Phiên LiveKit đóng (ứng viên rời) → worker gửi `candidate_left` (cố gắng, lỗi thì bỏ qua). FSM vào `disconnected`.
    - Ứng viên vào lại → `join-token` của VoxHire dispatch job mới (đã có) → `POST /sessions` trả buổi đã có → worker gửi
      `candidate_rejoined` (FSM tự xử lý hạn 5' đã qua khi nhận sự kiện, đã kiểm chứng). FSM về đúng phần đang dở; đang ở `in_coding` thì
      worker gọi lại `switch_mode` code để giao diện về màn làm bài; FSM nói câu chào lại và hỏi lại câu đang dở, chạy lại đồng hồ im lặng (**luật I32**, người dùng chốt 2026-10-27: "Sửa trong FSM"; worker không tự vá).
    - Quá 5' (FSM ở `awaiting_hr`) hoặc buổi đã kết thúc → worker gọi `end_interview` rồi rời phòng.
    - Giới hạn lát 1 *(Ruling)*: ứng viên không bao giờ quay lại thì không có ai gửi `tick`, buổi nằm ở `disconnected`
      và VoxHire giữ `in_progress` như hiện nay; Orchestrator tự quét và kết thúc là việc của lát 2 (X3).
  - Giữ nguyên: ghi transcript sang backend, xử lý vi phạm proctoring của VoxHire, kênh `end` điều khiển.
  - Orchestrator không trả lời (lỗi mạng / quá giờ): nói một câu xin lỗi cố định ngắn và thử lại ở lượt sau; quá N lần
    liên tiếp thì kết thúc buổi qua `end_interview` (N trong cấu hình).

### 2.5 Phần làm bài ở lát 1 — chốt một nửa (người dùng 2026-10-27)

**(a) Lời agent lúc làm bài — ĐÃ CHỐT:** giới thiệu + báo giờ + trả lời khi ứng viên hỏi, **không gợi ý lời giải**.
Dùng nhánh FSM có sẵn: lời ứng viên trong `in_coding` → `coding_speech` → một lượt agent (rào như hỏi đáp). Chưa có sự
kiện code (lát 2) nên agent không bình luận code.

**Đề bài = đề của VoxHire (Claude chọn, hệ quả bắt buộc của (a)):** agent phải trả lời theo đề đang hiện trên màn hình.
Worker đọc `assignment` từ `GET /interviews/{id}` của VoxHire và gửi kèm khi tạo buổi (`POST /sessions`); Orchestrator
thay danh sách bài của Assignment giả bằng (các) đề này — giữ quiz và câu hỏi đáp của Assignment giả. Không có đề
(VoxHire chưa tạo) → dùng đề giả và ghi log cảnh báo. Cơ chế nhận **danh sách** đề, không giả định 1 bài.

**(b) Số bài và cách kết thúc phần làm bài — ĐÃ CHỐT 01/11/2026** (team giao người dùng tự thiết kế; chi tiết và
requirement BE/FE ở `docs/orchestrator/yeu-cau-phan-lam-bai.md`). Đoạn dưới là cách lát 1 chạy trong lúc chờ team build. Plan lát 1 làm trước mọi phần
không phụ thuộc (b). Trong lúc chờ, phần làm bài kết thúc theo đồng hồ có sẵn của FSM (không viết code mới cho việc
này); nối nút **Nộp** của VoxHire (`/submit-assignment`) vào FSM là một task để trống trong plan, viết khi (b) chốt.

Hỏi đáp xong FSM sang `in_coding` → worker gọi `switch-mode` để giao diện hiện bài của VoxHire. FSM kết thúc → `end` →
backend VoxHire chấm và tạo báo cáo như hiện nay (Inspector giả của đồ án chạy nhưng kết quả chỉ ghi log, không thay
báo cáo của VoxHire tới lát 3).

## 3. Ràng buộc

- Nhánh `feat/ai-orchestrator`; không sửa `main`; mỗi lần push hỏi người dùng.
- Phần AI theo quy ước của đồ án (người dùng 2026-10-27); file VoxHire ngoài AI (`backend/`, `frontend/`) **không sửa**
  ở lát 1 (chỉ gọi API sẵn có). `docker-compose*.yml` chỉ thêm service.
- Không đổi logic FSM, Interview core, rào, lớp LLM; 424 test + 19 kịch bản của đồ án vẫn xanh; test VoxHire giữ nguyên
  kết quả (đã đỏ sẵn 16 + 3, không do mình).
- Key chỉ ở `.env` gốc repo; không vào log / commit.

## 4. Kiểm thử

- Test server với cổng giả (không mạng): tạo buổi → `candidate_joined` / precheck / quiz tạm → câu hỏi đầu; lời ứng viên
  → câu hỏi tiếp; `tick` qua 20 s im lặng → câu nhắc; hết giờ hỏi đáp → `switch_mode`; kết thúc → `end`; tạo buổi lần 2
  cùng id không tạo lại; hai sự kiện cùng buổi chạy tuần tự.
- Test worker (theo kiểu test wiring sẵn có của VoxHire, session giả): công tắc ngôn ngữ chọn đúng đường; đường
  Orchestrator không gắn LLM, không chạy `PacingClock`; hành động `say` / `switch_mode` / `end` gọi đúng hàm; Orchestrator
  lỗi → câu xin lỗi, quá N lần → kết thúc.
- Thử thật (người dùng, có LiveKit + Postgres + key): một buổi tiếng Việt end-to-end; một buổi tiếng Anh vẫn chạy luồng
  cũ.

## 5. Để người làm tự quyết (ghi lại là "Claude chọn")

Tên trường JSON của API; cách đọc cấp ứng viên (mặc định lấy từ cấu hình nếu chi tiết buổi không có); số N và câu xin
lỗi; cách lấy DSN Postgres từ biến môi trường sẵn có; tên biến cấu hình công tắc.

## 6. Người dùng đã chọn (2026-10-27)

1. Kênh nối: HTTP + `tick` mỗi giây, Orchestrator trả câu cần nói trong phản hồi.
2. Câu hỏi chính lát 1: Planning giả của đồ án (Planning thật của VoxHire ở lát 3).
3. Kiểm thiết bị + quiz: tạm tự cho qua ở lát 1.
4. Ngôn ngữ: công tắc, tiếng Việt → Orchestrator, tiếng Anh → luồng cũ.
5. Sau hỏi đáp: nối vào luồng sẵn có của VoxHire (`switch-mode`, `/end`, báo cáo của VoxHire). Phần làm bài: (a) lời agent đã chốt, (b) số bài / cách kết thúc đã chốt 01/11 (§2.5).
8. Rớt mạng / tải lại trang ở lát 1: tiếp tục chỗ dở trong 5' (chốt lại 2026-10-27; lựa chọn cũ "kết thúc như VoxHire" dựa trên mô tả sai).
6. Lưu trạng thái: Postgres sẵn có, schema riêng, ngay từ lát 1.
7. Prompt: v7.
