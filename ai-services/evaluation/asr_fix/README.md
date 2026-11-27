# Bộ đo lớp sửa lỗi ASR

Đo xem lớp sửa lỗi ASR (thiết kế: `__document__/asr-sua-loi/thiet-ke.md`) có làm tốt hơn chữ thô của STT không, và có đổi nghĩa câu của ứng viên không. Không gọi STT/LLM thật ở bước này; lệnh tốn tiền chỉ có ở các task sau và luôn qua `cost.py`.

## Cài đặt

```bash
cd ai-services
.venv/bin/pip install -r requirements-dev.txt      # venv tạo bằng uv thì: uv pip install --python .venv/bin/python -r requirements-dev.txt
```

`jiwer==4.0.0` (cùng bản `evaluation/stt/requirements.txt`) là thư viện mới duy nhất.

## Chạy

Từ `ai-services/`:

```bash
# 1. Chữ thô qua lớp sửa (Task 1 chỉ có --layers none: fixed = raw)
.venv/bin/python evaluation/asr_fix/apply_fix.py --round goc --set kit      --source <jsonl thô> --layers none
.venv/bin/python evaluation/asr_fix/apply_fix.py --round goc --set kit-text --layers none          # chữ đúng, không cần --source
.venv/bin/python evaluation/asr_fix/apply_fix.py --round goc --set techtest --source <jsonl thô> --layers none
# 2. Chấm
.venv/bin/python evaluation/asr_fix/score_fix.py --round goc --run evaluation/asr_fix/runs/goc/*.jsonl
# 3. Báo cáo markdown
.venv/bin/python evaluation/asr_fix/report.py --round goc    # -> __document__/asr-sua-loi/ket-qua-<ngày>-goc.md
# Test
.venv/bin/python -m pytest evaluation/asr_fix/tests test/asr_fix -q
```

- Bộ kit: âm thanh nằm ở `data/<nguoiN>/` cùng `meta.jsonl` do trang thu âm (`recorder/`) ghi; `manifests.kit_rows` chọn dòng theo luật của `recorder/core.py::recorded_ids` (có dòng meta, file tồn tại), thêm id phải là `s01..s40` hoặc `l01..l10` và có trong kit. 50 câu (40 ngắn + 10 dài), 5 hồ sơ; cho phép chỉ 1 người nói, báo cáo tự in số người nói.
- Bộ `techtest`: manifest `evaluation/stt/manifest.techtest.jsonl` (chỉ đọc) và nhãn tay `data/techtest-terms.jsonl` (`{"id","terms","checked"}`; chỉ nhãn `checked: true` được dùng). `apply_fix --set techtest` chấm **chỉ các câu có nhãn** khi có ít nhất một nhãn đã soát, chưa có nhãn nào thì chấm **tất cả** câu (term_acc khi đó là n/a); lựa chọn được ghi vào `<run>.meta.json` (`rows_used`) và in trong "Lưu ý". Câu không có chữ thô trong `--source` (dòng lỗi STT hoặc vắng id) không được chấm; số câu đó (`missing_in_source`) cũng in trong "Lưu ý".
- `không` tính vào cả cột `negation` lẫn `number` của `violations` (plan quy định), nên hai cột không độc lập.
- File `--source`: JSONL của STT, mỗi dòng có `id` (phần sau `__` bị cắt) và `text` hoặc `segments`; `model` và `run_date` (nếu có) được ghi vào "Lưu ý".
- Bản ghi một lượt sửa: `{"id","raw","fixed","replacements","suspects","added_ms","llm","llm_ms"}` (kèm `set`).
- `runs/<vòng>/` và `data/` bị git bỏ qua. **Chỉ so số trong cùng một vòng (`--round`).**

## Lớp 3: chọn model (`llm_bench.py`)

LLM nhỏ đề xuất thay thế từ ngữ cảnh (`app/asr_fix/llm_fix.py`, tắt mặc định: `asr_fix_llm_model = ""`). Chọn model bằng đo, mỗi pha tốn tiền có `--dry-run` in ước tính (lần gọi, USD, phút) trước và ghi một dòng vào sổ chi phí:

```bash
.venv/bin/python evaluation/asr_fix/llm_bench.py list                    # miễn phí: runs/llm-models-<ngày>.json
.venv/bin/python evaluation/asr_fix/llm_bench.py sieve --dry-run         # pha A: sàng p95 <= 0,8 s, JSON hỏng <= 10 %
.venv/bin/python evaluation/asr_fix/llm_bench.py quality --dry-run       # pha B: lớp 2 + 3 qua AsrFixer thật + 50 câu kit đúng
.venv/bin/python evaluation/asr_fix/llm_bench.py quality --vi-fixes --candidates <id>   # model được chọn, bật vi_fixes
.venv/bin/python evaluation/asr_fix/llm_bench.py report                  # -> __document__/asr-sua-loi/ket-qua-<ngày>-lop3.md
```

Chữ thô lấy từ `--source` (mặc định `runs/lop1/guard-natural-0.8.jsonl`, chữ lớp 1; không gọi lại STT). `--rpm` giãn nhịp (mặc định 30), 429 chờ theo Retry-After. In kèm chất lượng bộ kích hoạt của lớp 2 (bao nhiêu câu bị gọi LLM, bao nhiêu câu thật sự còn thiếu thuật ngữ, trần độ đúng).

## Nguồn chép

Mỗi file chép có dòng đầu `# chép từ evaluation/stt/<file> @ <hash HEAD lúc chép>, không sửa logic`; không ghi vào `evaluation/stt/`.

| File ở đây | Chép từ (HEAD `af706e4`) | Phần chép |
|---|---|---|
| `metrics.py` | `evaluation/stt/normalize.py`, `score.py` | `normalize`, `word_errors`, `wer`, `_find`, `cs_stats` |
| `manifests.py` | `evaluation/stt/score_sets.py` | luật ASCII (`ONSETS` đến `_kept`), `ascii_candidates` gộp thêm cụm |
| `cost.py` | `evaluation/stt/run_groq.py` | `GROQ_V3_USD_PER_H`, `GROQ_PRICE_CHECKED`, `MIN_BILLED_S` |

## Chi phí

`cost.py`: trần `CAP_USD = 2.0` cho cả đợt đo (gồm tiền LLM phỏng vấn của bộ live), sổ `runs/cost-ledger.jsonl`. Mỗi lượt chi đúng một dòng sổ mang cả `estimate` và `actual`, ghi một lần sau khi chạy (trùng `kind`/`label` thì `ValueError`). Lệnh tốn tiền phải gọi `guard_budget(ước tính)` trước (dừng bằng `SystemExit` khi đã chi + ước tính vượt trần) và `record(...)` sau. Giá Groq v3: 0,111 USD/giờ âm thanh, tối thiểu 10 giây mỗi request, giá đọc ngày 2026-11-02.

## Giấy phép

Câu kit, JD và CV giả định do nhóm tự soạn. Chữ `vi-asr-tech-test` (CC BY-NC 4.0), nhãn thuật ngữ của nó, transcript máy và âm thanh **không commit**: chúng chỉ nằm trong `data/` và `runs/` (git bỏ qua). Code ở đây chép lại phần nhỏ từ `evaluation/stt/` của cùng repo.
