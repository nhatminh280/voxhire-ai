# Lớp sửa lỗi nhận dạng giọng nói (ASR) trên đường orchestrator: Implementation Plan v2

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Bản:** v2, 10/11/2026, viết trên HEAD `6157db1` (nhánh `feat/ai-orchestrator`). Thay `plan.md` (v1, 05/11, trên `325b0e6`); v1 giữ
nguyên để đối chiếu. Lý do và bằng chứng từng thay đổi: `review-2026-11-10.md`. Mỗi task ghi "(đổi so với v1: ...)".

**Goal:** Thuật ngữ tiếng Anh trong lời ứng viên tiếng Việt tới Orchestrator được viết đúng mà không đổi nghĩa câu; độ đúng thuật
ngữ ≥ 75 % (từ 60,7 %), thời gian thêm **càng ít càng tốt** (quyết định 10/11: không lấy 1 s làm mục tiêu; trong các cấu hình đạt độ đúng, chọn cái nhanh nhất); có số đo trên giọng người dùng (1 người) + `vi-asr-tech-test`; bộ live
`evaluation/live_session` không tệ đi; chữ gốc và các thay thế được lưu phía AI.

**Architecture:** Gói thuần `app/asr_fix/` (từ vựng, luật chống đổi nghĩa, dò gần âm, prompt Whisper, LLM nhỏ) có test riêng. Server
Orchestrator dựng từ vựng của buổi từ JD/CV/kế hoạch/đề (endpoint mới) và lưu chữ gốc + thay thế trong `InterviewContext.asr_log`
(trường tuỳ chọn). Worker: trong `OrchestratorVoiceAgent.stt_node`, FINAL đi qua bộ lọc câu bịa trên chữ thô, rồi `AsrFixer`
(lớp 2, lớp 3 có hạn giờ), rồi mới báo "đã giữ" cho driver; thời gian sửa tính vào `stt_in_flight` để G2/G2-C coi lượt là đang dở.
Danh sách đoạn của lượt được lấy trong `deliver_turn` (cả đường nhắc nhở G2). Mọi cờ tắt mặc định; chỉ bật sau cổng đo (Task 11)
và cổng live (Task 12). Bộ đo `evaluation/asr_fix/` chạy đúng code đó trên bản chép thô của STT.

**Tech Stack:** Python 3.12, pydantic v2, FastAPI, LangGraph, livekit-agents 1.6.9 (`openai.STT.update_options(prompt=...)`, qua
`ProbedSTT.__getattr__`), `sea-g2p==0.7.6` (Apache-2.0, đã có), `app.llm.LlmClient` (đã có), pytest (`asyncio_mode=auto`),
`jiwer==4.0.0` (chỉ cho bộ đo).

**Spec:** `ai-services/__document__/asr-sua-loi/thiet-ke.md` (bản 05/11/2026, ràng buộc; chỗ lệch được người dùng duyệt ghi ở mục
cuối). Bộ ghi âm: `ai-services/evaluation/asr_fix/kit/` + `recorder/`. Bộ live: `ai-services/evaluation/live_session/`. Hợp đồng:
`docs/orchestrator/hop-dong-api.md`. Đề xuất cho team: `docs/orchestrator/de-xuat-be-fe.md`.

## Global Constraints

- Nhánh `feat/ai-orchestrator`; không push.
- **Chỉ sửa `ai-services/` và `docs/orchestrator/`.** Không sửa `backend/`, `frontend/`, `docker-compose*.yml`, `configs/*` (kể cả
  `configs/llm.toml`: thiết lập lớp 3 nằm ở `app/config.py`, *Claude chọn*). `ai-services/Dockerfile` được sửa một bước (Task 4).
  Bật cờ cho bộ live bằng file chồng mới `evaluation/asr_fix/compose-asr-on.yml`, không sửa compose và không đụng `.env`.
- **Không ghi vào `evaluation/stt/` và `__document__/stt-benchmark/`** (session khác sở hữu). Chỉ đọc; thứ cần dùng thì **chép** vào
  `evaluation/asr_fix/` với dòng đầu `# chép từ evaluation/stt/<file> @ <hash HEAD lúc chép>, không sửa logic`. Không ghi đè số của
  bộ live cũ (`evaluation/live_session/runs/2026-11-10-bd85fa5.md`).
- **Không đọc, in hay source `.env`.** Kiểm cấu hình STT chỉ in loại endpoint, model id và giá trị đúng/sai (Task 0).
- **Đường legacy giữ nguyên hành vi:** không sửa `build_stt` (`app/infra/stt/__init__.py`), nhánh legacy của `entrypoint`,
  `ProbedSTT`. `OrchestratorVoiceAgent` không có `fixer` chạy y như HEAD, kể cả lời gọi `on_turn(text)` một tham số (test hiện có
  giữ nguyên, không sửa fake).
- Lớp sửa lỗi chỉ chạy khi `settings.asr_fix_enabled` **và** `(language or "").strip().lower() == "vi"` (khớp `build_stt`, nơi
  `"vi-VN"` cũng không vào STT tiếng Việt).
- **Luật chống đổi nghĩa (nguyên văn thiết kế, có test):** mỗi thay thế tối đa 3 chữ mỗi bên; bỏ mọi thay thế chạm `không`, `chưa`,
  `chẳng`, `chả`, `đâu`, `đừng`, `không phải`, `chưa từng`, `không hề`, `chưa bao giờ`; không đổi số. Không chắc thì giữ chữ gốc.
  Lớp 3 chỉ trả danh sách thay thế, code áp dụng, không nhận câu viết lại. Ứng viên nói đúng một công nghệ khác thì giữ.
- **Không chữ ứng viên trong log** (quy ước `app/agents/interview/log_redact.py`): log chỉ số đếm và thời gian (`asr fix: 2 replaced,
  1 suspect, llm 420 ms, 431 ms total`). Không có cờ in chữ (đổi so với v1: bỏ `asr_fix_debug_text`). Xem chữ gốc/đã sửa qua
  `GET /sessions/{id}/asr-log`, route chỉ có khi `ORCHESTRATOR_ASR_LOG_ROUTE=1` (máy dev). `LlmClient` của lớp 3 dùng
  `log_content=False`.
- Setting mới chỉ có mặc định trong `app/config.py` (env ghi đè); mọi cờ mặc định **tắt** tới Task 12.
- Không gọi LLM/STT thật trong test (`test/`, `evaluation/asr_fix/tests/`, `evaluation/live_session/tests/`). Lệnh tốn tiền chỉ ở
  Task 9, 10, 11, 12: luôn chạy `--dry-run` in ước tính trước, **người dùng duyệt**, sổ `evaluation/asr_fix/runs/cost-ledger.jsonl`
  chặn khi tổng > **2,00 USD** (gồm cả tiền LLM phỏng vấn của bộ live ở Task 12). Sắp chạm trần thì dừng hỏi.
- Không commit âm thanh, transcript máy, chữ `vi-asr-tech-test` (CC BY-NC 4.0), nhãn thuật ngữ của nó, hay danh sách từ tiếng Việt
  (CC BY-SA 4.0): tất cả nằm trong `evaluation/asr_fix/data/`, `evaluation/asr_fix/runs/` hoặc `app/asr_fix/data/` (gitignore). Chỉ
  commit code, câu kit (nhóm tự soạn) và báo cáo số.
- Mọi số trong báo cáo do code sinh; chỉ so trong cùng một vòng (`--round`); mỗi báo cáo tự in khối "Lưu ý" (cỡ bộ, **1 người nói**,
  nguồn từ vựng, model STT thật, chi phí, ngày chạy).
- Mỗi thay đổi có test đỏ trước. Chú thích ngắn như code xung quanh; `(Claude chọn)` cạnh lựa chọn của Claude.
- Đường dẫn trong **Files** tính từ `ai-services/`, trừ `docs/...` tính từ gốc repo; `git add` dùng đường dẫn từ gốc repo.
- Lệnh test chạy từ `ai-services/` (baseline đo 10/11 trên HEAD `6157db1`):
  - Orchestrator: `.venv/bin/python -m pytest test/orchestrator -q` → **1166 passed, 4 deselected**.
  - Worker: `.venv/bin/python -m pytest test/interview -q` → **763 passed**.
  - Toàn bộ: `.venv/bin/python -m pytest -q` → **2264 passed, 4 deselected**; sau mỗi task 0 đỏ (Task 1 thêm `test/asr_fix` vào
    `testpaths`, nên số tăng theo test mới).
  - Bộ đo: `.venv/bin/python -m pytest evaluation/asr_fix/tests -q` (ngoài `testpaths`).
  - Bộ live: `.venv/bin/python -m pytest evaluation/live_session/tests -q` → **46 passed**.
  - Kịch bản: `.venv/bin/python -m app.orchestrator.run --all --quiet` → **28 dòng `ĐẠT`**, không đổi.
- Sau mỗi task: `codegraph sync ~/Desktop/VoxHire`. Commit từ gốc repo, mỗi task một commit:
  `git -c user.name="<author-name>" -c user.email=<author-email> commit -m "<tiêu đề>" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`.
- **Model khi thực thi (người dùng chốt 10/11):** Sonnet viết code mọi task. Opus review các task đụng thời gian lượt hoặc nhiều
  thành phần: Task 3, 6, 7, 8, 12, 13 (ghi ở dòng **Model** của từng task). Task khác: Sonnet tự soát theo checklist của task.

## Review Focus

1. Ứng viên nói **đúng một công nghệ khác** với từ vựng ("MySQL" khi JD có "PostgreSQL", "Redux"/"Redis", "Flask"/"FastAPI"): giữ
   nguyên. Test: Task 5 `test_other_real_technology_is_never_rewritten`; Task 10 `test_llm_fix_must_be_a_vocabulary_term_unless_vi_fixes`.
2. **Thời gian lượt và nhắc nhở:** trong lúc sửa, lượt vẫn là "đang dở" với G2-C và R4b, kể cả khi đã quá cửa sổ yên 3 s; `on_text`
   chỉ chạy sau khi sửa. Test: Task 8 `test_fix_counts_as_stt_in_flight`,
   `test_pending_turn_stays_true_while_fixing_past_the_quiet_window`, `test_reminder_deferral_waits_for_a_slow_fix`,
   `test_on_text_fires_after_the_fix`, `test_fix_total_time_is_capped`.
3. Lời bị giữ (I1), gộp mảnh (S4), nối tiếp sau khi cắt (R4) và lượt do nhắc nhở commit (G2): mọi đoạn chữ gốc còn đủ, đúng thứ tự,
   dưới đúng lượt; đoạn của lượt bị LiveKit xoá không dính sang lượt sau. Test: Task 6 `test_held_line_keeps_its_asr_segments`,
   `test_merge_appends_asr_entry_to_same_turn`; Task 7 `test_merged_fragments_carry_their_asr`; Task 8
   `test_committed_turn_carries_its_asr`, `test_stale_segments_of_a_cleared_turn_are_not_sent`.
4. Từ vựng chưa tới, lấy lỗi, rỗng; danh sách từ tiếng Việt vắng mặt: chữ đi qua nguyên vẹn hoặc chỉ gộp cụm Latin, không lỗi, không
   gọi LLM. Test: Task 7 `test_fixer_without_vocabulary_passes_text_through`, `test_vocabulary_fetch_failure_keeps_old_terms`; Task 4
   `test_missing_word_list_never_replaces_vietnamese`.
5. Không chữ ứng viên (thô hay đã sửa) trong log; checkpoint cũ và worker cũ vẫn chạy. Test: Task 8
   `test_stt_node_yields_fixed_text_and_logs_counts_only`; Task 6 `test_old_checkpoint_without_asr_log_loads`,
   `test_candidate_spoke_without_asr_is_unchanged`; Task 12 `test_raw_asr_text_in_logs_counts_as_leak`.

## Danh sách task (v1 → v2)

| v2 | Nội dung | v1 |
|---|---|---|
| 0 | Kiểm trước: baseline, STT thật, ghi âm (người dùng) | mới |
| 1 | Bộ đo: manifest, chấm điểm, sổ chi phí | 1 |
| 2 | Nhãn tay ~150 câu tech-test, số gốc | 2 |
| 3 | Từ vựng của buổi, endpoint `vocabulary` | 3 |
| 4 | Luật chống đổi nghĩa, danh sách từ tiếng Việt (không commit) | 4 |
| 5 | Lớp 2 dò gần âm, đo | 5 |
| 6 | `asr_log` phía Orchestrator, route dev | 6 |
| 7 | `AsrFixer` + ống dẫn driver (từ vựng, `asr` theo lượt), chưa nối `stt_node` | nửa đầu 7 |
| 8 | Nối vào `stt_node` / `deliver_turn`: thời gian, G2-C, log | nửa sau 7 (viết lại) |
| 9 | Lớp 1 prompt Whisper (tốn tiền) | 8 |
| 10 | Lớp 3 LLM nhỏ (tốn tiền) | 9 |
| 11 | Đo trên giọng người dùng + tech-test, chọn cấu hình (cờ vẫn tắt) | 10 Step 1–5, 7 |
| 12 | Cổng bộ live, bật cờ, `ket-qua.md`, buổi thật | 10 Step 6, 8, 9 (mới: cổng live) |
| 13 | Chia đoạn (có điều kiện) | 11 |

---

### Task 0: Kiểm trước (không code, không tốn tiền)

(đổi so với v1: task mới. Baseline cũ đã sai; STT thật cần xác nhận vì compose mặc định không phải Groq v3; ghi âm chạy song song.)

**Model:** Sonnet.

- [ ] **Step 1: Baseline.** Từ `ai-services/`: 5 lệnh ở Global Constraints. Phải ra đúng 1166/4, 763, 2264/4, 46, 28 `ĐẠT`; khác thì
  dừng, báo người dùng (code đã đổi từ 10/11), cập nhật số trong plan trước khi đi tiếp.
- [ ] **Step 2: STT thật.** Với stack đang chạy (`docker compose up -d`):
  `docker compose exec -T interview-agent python -c "from app.config import settings as s; from urllib.parse import urlparse as u; h=u(s.stt_vi_base_url).hostname or ''; print('groq' if h.endswith('groq.com') else 'other', s.stt_vi_model, s.stt_vi_api_key.startswith('gsk_'))"`.
  Chỉ in loại endpoint, model id, `True/False`; không in host, không in khoá. Ghi kết quả vào đầu báo cáo Task 2.
  - `groq whisper-large-v3 True` → plan chạy như viết.
  - Khác → bộ đo STT (Task 9, 11) gọi đúng endpoint/model đang chạy (`run_stt.py --base-url-env STT_VI_BASE_URL --model <id>`),
    lớp 3 dùng `OPENROUTER_API_KEY` (khoá đã có, quyết định 05/11), và "Lưu ý" ghi rằng 60,7 % là số của Groq v3.
- [ ] **Step 3: Ghi âm (người dùng, song song với Task 1–10).** `evaluation/asr_fix/recorder` (xem `recorder/README.md`), người nói
  `nguoi1`, bộ "50 câu (ngắn + dài)". File ra `evaluation/asr_fix/data/nguoi1/nguoi1_<id>.wav` + `meta.jsonl`. Cần xong trước Task 11.
- [ ] Không commit.

### Task 1: Bộ đo — manifest, từ vựng mô phỏng, chấm điểm, sổ chi phí

(đổi so với v1: đọc layout của trang thu âm (`data/<nguoi>/` + `meta.jsonl`), id `s01..s40` và `l01..l10`, 50 câu, cho phép 1 người
nói; dòng đầu bản chép ghi hash HEAD lúc chép; thêm `kind="long"` vào thống kê.)

**Model:** Sonnet.

**Files:**
- Create: `evaluation/asr_fix/{metrics.py, manifests.py, cost.py, apply_fix.py, score_fix.py, report.py, README.md}`,
  `evaluation/asr_fix/tests/{conftest.py, test_metrics.py, test_manifests.py, test_cost.py}`
- Create: `app/asr_fix/__init__.py`, `app/asr_fix/rules.py`, `test/asr_fix/__init__.py`, `test/asr_fix/test_rules.py`
- Modify: `requirements-dev.txt` (+ `jiwer==4.0.0`, cùng bản `evaluation/stt/requirements.txt`), `pytest.ini` (`testpaths` + `test/asr_fix`)

**Interfaces:**
- `app/asr_fix/rules.py`: `NEGATIONS: tuple[str, ...]` = 10 cụm nguyên văn (thứ tự như Global Constraints); `MAX_WORDS = 3`;
  `NUMBER_WORDS: frozenset[str]` = `{"không","một","mốt","hai","ba","bốn","tư","năm","lăm","sáu","bảy","tám","chín","mười","mươi",
  "trăm","nghìn","ngàn","triệu","tỷ","tỉ","linh","lẻ","rưỡi"}` *(Claude chọn)*.
- `metrics.py`: chép `normalize`, `word_errors`, `wer`, `_find`, `cs_stats` (từ `evaluation/stt/normalize.py`, `score.py`); thêm
  `compact(s) -> str`; `join_terms(text_norm: str, terms) -> str`; `term_counts(ref, hyp, terms) -> dict` (`total`, `hit` = Σ min(đếm
  hyp, đếm ref), `extra`); `scored_wer(refs, hyps, terms_per_row) -> float`; `TRAP_WORDS = ("bản đồ", "cát", "cà phê", "nốt",
  "đốc công", "rát")`; `violations(raw, fixed, ref=None) -> dict[str, int]` (khoá `negation`, `number`, `trap`, `broke_correct`);
  `percentile(values, q)`. Định nghĩa từng khoá như v1 Task 1.
- `manifests.py`:
  - `KIT_ID = r"^(s\d{2}|l\d{2})$"`, `SPEAKER = r"^nguoi[1-9]$"`.
  - `load_kit(kit_dir) -> tuple[list[dict], dict[str, dict]]` (50 câu, 5 hồ sơ).
  - `kit_rows(kit_dir, data_dir) -> list[dict]`: mỗi thư mục `data_dir/<speaker>/` khớp `SPEAKER`, đọc `meta.jsonl` (mỗi dòng có
    `id`, `file`), giữ dòng có `id` khớp `KIT_ID`, `id` có trong kit và file tồn tại (cùng luật `recorder/core.py::recorded_ids`);
    dòng ra `id=f"{speaker}_{sid}"`, `speaker`, `sentence`, `audio`, `text`, `terms`, `kind`, `profile`, `question` (câu dài; còn
    lại `""`); sắp theo `(speaker, sid)`.
  - `kit_text_rows(kit_dir)` (một dòng mỗi câu, `audio=None`, `id=sid`).
  - `techtest_rows(stt_manifest, labels_path | None)`, `ascii_candidates(text)`, `sim_vocab(terms, pool, key, drop=0.3, extra=5)`,
    `vocab_for(row, profiles, pool, source: Literal["kit", "builder"] = "kit")`: như v1 Task 1.
- `cost.py`: `CAP_USD = 2.0`; `GROQ_V3_USD_PER_H = 0.111`, `GROQ_PRICE_CHECKED = "2026-11-02"`, `MIN_BILLED_S = 10.0` (chép từ
  `run_groq.py`); `LEDGER = runs/cost-ledger.jsonl`; `stt_cost(durations)`; `llm_cost(calls, in_tokens, out_tokens, price_in_per_m,
  price_out_per_m)`; `spent(ledger=LEDGER)`; `guard_budget(estimate, ledger=LEDGER)` (`SystemExit` khi `spent + estimate > CAP_USD`);
  `record(kind, label, estimate, actual, ledger=LEDGER)`.
- Bản ghi một lượt sửa: `{"id","raw","fixed","replacements":[...],"suspects":int,"added_ms":float,"llm":str,"llm_ms":float|None}`.
  `apply_fix.py --round R --set kit|kit-text|techtest --source <jsonl thô> --layers none --out runs/<R>/<tên>.jsonl` (Task 1 chỉ có
  `none`). `score_fix.py --round R --run <jsonl>...` → `runs/scores-<R>.json` (mỗi run: `n`, `term_acc`, `wer`, tổng `violations`,
  `added_ms` p50/p95, đếm `llm`; kit thêm theo `kind` gồm `long`, và theo `speaker`). `report.py --round R` →
  `__document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-<R>.md`.

- [ ] **Step 1: Write the failing tests** — như v1 Task 1 (`test_negation_list_is_verbatim`, `test_join_terms_merges_split_terms`,
  `test_term_counts_ignore_case_and_spacing`, `test_violations`, `test_sim_vocab_is_seeded_and_realistic`, `test_budget_cap`,
  `test_stt_cost_uses_min_billed`, `test_score_and_report_end_to_end`), thay test kit bằng:

```python
def test_kit_has_50_sentences_and_5_profiles():
    rows, profiles = load_kit(KIT)
    assert len(rows) == 50 and len(profiles) == 5
    assert sum(r["kind"] == "long" for r in rows) == 10

def test_kit_rows_follow_recorder_layout(tmp_path):
    # data/nguoi1/meta.jsonl: s01 (file có), l03 (file có), s02 (file thiếu), x99 (id lạ); data/khac/ (tên lạ)
    assert [r["id"] for r in kit_rows(KIT, tmp_path)] == ["nguoi1_l03", "nguoi1_s01"]
    assert kit_rows(KIT, tmp_path)[0]["question"] != ""   # câu dài mang câu hỏi
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/pip install jiwer==4.0.0` rồi
  `.venv/bin/python -m pytest evaluation/asr_fix/tests test/asr_fix -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces; `conftest.py` thêm `ai-services/` và `evaluation/asr_fix/` vào `sys.path`.
- [ ] **Step 4: Run** → PASS; toàn bộ 0 đỏ.
- [ ] **Step 5: Commit** `ai-services/evaluation/asr_fix ai-services/app/asr_fix ai-services/test/asr_fix ai-services/requirements-dev.txt ai-services/pytest.ini`
  — `feat(asr): bo do lop sua loi ASR (manifest theo trang thu am, cham diem, so chi phi)`.

### Task 2: Nhãn tay ~150 câu tech-test và số gốc (không tốn tiền)

(đổi so với v1: chỉ thêm dòng "STT thật" từ Task 0 vào "Lưu ý"; còn lại giữ.)

**Model:** Sonnet.

**Files:** như v1 Task 2 (`evaluation/asr_fix/labels.py`, `evaluation/asr_fix/tests/test_labels.py`; local `data/techtest-terms.jsonl`,
`runs/source/groq-v3-plain.techtest.jsonl` + `runs/source/SHA256SUMS`; commit `__document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-goc.md`).

**Interfaces:** `pick_subset(rows, n=150, seed=13)`, `draft(ids, rows)`, `validate(labels, rows)`, `split_of(id) -> Literal["tune",
"test"]` (byte cuối `sha256(id)` chẵn → `tune`) *(Claude chọn: chỉnh ngưỡng trên `tune`, báo cáo trên `test`)*; CLI `labels.py draft|validate`.

- [ ] **Step 1–4:** tests `test_ascii_candidates_merge_runs`, `test_pick_subset_is_stable_and_capped`,
  `test_validate_flags_term_missing_from_reference`, `test_split_is_deterministic_and_roughly_half` (508 id giả: tỉ lệ `tune` trong
  [0,4; 0,6]); FAIL → implement → PASS.
- [ ] **Step 5: Gắn nhãn.** Claude soát từng câu, đặt `checked: true`; người dùng soát 20 dòng (`random.Random(7)`); `validate` → 0 lỗi.
- [ ] **Step 6: Số gốc.** Chép `evaluation/stt/runs/bo-moi/techtest/groq-v3-plain.jsonl` vào `runs/source/` kèm `sha256sum`;
  `apply_fix --round goc --layers none`, `score_fix`, `report`. "Lưu ý": khác cách đếm với 60,7 %; STT thật theo Task 0.
- [ ] **Step 7: Commit** `ai-services/evaluation/asr_fix/labels.py ai-services/evaluation/asr_fix/tests/test_labels.py ai-services/__document__/asr-sua-loi/ket-qua-*-goc.md`
  — `data(asr): nhan thuat ngu tech-test (local) va so goc v3`.

### Task 3: Từ vựng của buổi và endpoint `GET /sessions/{id}/vocabulary`

(đổi so với v1: `OrchestratorClient` thêm `_get` (hiện chỉ có `_post`); `test_kit_profiles_recall` chạy trên đủ 5 hồ sơ với kit 50
câu; còn lại giữ.)

**Model:** Sonnet viết; Opus review (hợp đồng Orchestrator ↔ worker).

**Files:**
- Create: `app/asr_fix/vocab.py`, `test/asr_fix/test_vocab.py`
- Modify: `app/orchestrator/sessions.py`, `app/orchestrator/serve.py`, `app/agents/interview/orchestrator_path.py`
  (`OrchestratorClient`), `evaluation/asr_fix/manifests.py` (`source="builder"` thành mặc định), `docs/orchestrator/hop-dong-api.md` (mục 3.5)
- Test: `test/orchestrator/test_serve.py`, `test/orchestrator/test_sessions.py`, `test/interview/unit/test_orchestrator_path.py`

**Interfaces:**
- `vocab.MAX_TERMS = 60` *(Claude chọn)*; `extract_terms(text: str) -> list[str]` và `build_vocabulary(*, jd: str, cv: str, plan:
  PlanContract | None = None, assignment: AssignmentContract | None = None, phase: Literal["qa", "coding"] = "qa", max_terms: int =
  MAX_TERMS) -> list[str]`: luật và thứ tự ưu tiên như v1 Task 3 (`plan.jd_skills` core → jd_gap → verify_cv, `skill_evidence[].name`,
  CV, JD, `assignment.qa_questions[].text`, rồi đề bài: `function_name` trừ `"solution"`, module import trong `starter_code` /
  `starter_files`, `title + statement`; `coding` đưa phần đề bài lên đầu).
- `sessions.SessionVocabulary(BaseModel)`: `interview_id: str`, `phase: Literal["qa", "coding"]`, `terms: list[str]`.
  `SessionStore.vocabulary(interview_id) -> SessionVocabulary` (`phase = "coding"` khi `ctx.state == S.in_coding`; dùng
  `ctx.request.jd`, `ctx.request.cv`, `ctx.plan`, `ctx.assignment`; không đụng hộp thư, không giữ khoá lâu hơn `get`).
- Route `GET /sessions/{interview_id}/vocabulary` → `SessionVocabulary`; không có buổi → 404 (qua `call(...)` như `get_session`).
- `OrchestratorClient._get(path: str) -> dict`; `OrchestratorClient.vocabulary(interview_id: str) -> dict` (hạn `VOCAB_TIMEOUT_S = 2.0`,
  hằng module, không dùng hạn 75 s của `_post`).
- Hợp đồng mục 3.5: body ví dụ, "không đụng hộp thư", "không có chữ ứng viên", worker gọi lúc bootstrap và khi vào `in_coding`.

- [ ] **Step 1: Write the failing tests** — `test_extract_terms_keeps_terms_and_phrases`, `test_vocabulary_priority_qa_vs_coding`,
  `test_vocabulary_is_capped_and_deduped` (100 → 60; "fastapi" + "FastAPI" → một), `test_kit_profiles_recall` (mỗi hồ sơ ≥ 0,9
  `vocabulary_realistic`, mọi thuật ngữ có trong JD+CV), `test_vocabulary_endpoint` (200, `phase "qa"`, `terms` khác rỗng; id lạ → 404),
  `test_store_vocabulary_switches_phase_in_coding`, `test_client_vocabulary_get` (MockTransport: `GET /sessions/i1/vocabulary`).
  Giá trị ghim như v1 Task 3.
- [ ] **Step 2: Run to verify it fails** —
  `.venv/bin/python -m pytest test/asr_fix/test_vocab.py test/orchestrator/test_serve.py test/orchestrator/test_sessions.py test/interview/unit/test_orchestrator_path.py -q` → FAIL.
- [ ] **Step 3: Implement**; viết mục 3.5.
- [ ] **Step 4: Run** → PASS; Orchestrator suite, Worker suite, bộ đo xanh; kịch bản 28 `ĐẠT`.
- [ ] **Step 5: Commit** `ai-services/app/asr_fix/vocab.py ai-services/app/orchestrator/sessions.py ai-services/app/orchestrator/serve.py ai-services/app/agents/interview/orchestrator_path.py ai-services/evaluation/asr_fix/manifests.py ai-services/test docs/orchestrator/hop-dong-api.md`
  — `feat(asr): tu vung cua buoi tu JD/CV/ke hoach/de bai, endpoint vocabulary`.

### Task 4: Luật chống đổi nghĩa và danh sách từ tiếng Việt (không commit)

(đổi so với v1: theo quyết định 05/11, **không commit** `vi_words.txt`; script tải nằm ở `scripts/` để image tự tải lúc build; thiếu
file thì lớp 2 không bao giờ thay chữ Việt; test danh sách chỉ chạy khi file có.)

**Model:** Sonnet.

**Files:**
- Create: `app/asr_fix/guard.py`, `app/asr_fix/data/.gitignore` (`*` trừ `.gitignore`), `scripts/fetch_vi_words.py`,
  `test/asr_fix/test_guard.py`
- Modify: `Dockerfile` (một bước sau `COPY ai-services/app ./app`:
  `COPY ai-services/scripts/fetch_vi_words.py ./scripts/fetch_vi_words.py` và
  `RUN python scripts/fetch_vi_words.py --out app/asr_fix/data || echo "vi_words: not fetched, layer 2 runs Latin-only"`)

**Nguồn:** như bảng v1 Task 4 (chọn Wiktionary/kaikki.org, CC BY-SA 4.0; dự phòng `hermitdave/FrequencyWords`; không dùng nguồn chưa rõ
giấy phép). `fetch_vi_words.py`: tải, đọc giấy phép trên trang nguồn lúc tải (khác bảng → thoát mã ≠ 0, không ghi file), lọc
`lang_code == "vi"`, 2–4 âm tiết, NFC chữ thường; ghi `vi_words.txt` và `LICENSE-vi_words.txt` (URL, giấy phép, ngày tải, `sha256`
file nguồn, câu "tác phẩm phái sinh theo CC BY-SA 4.0"). Không tự thêm từ bẫy của kit.

**Interfaces:**
- `WORDS_PATH = Path(__file__).parent / "data" / "vi_words.txt"`; `vi_words_available() -> bool`; `is_vi_word(span: str) -> bool`
  (NFC chữ thường, nạp một lần bằng `functools.cache`; file thiếu → `False` và một dòng `logger.warning("asr fix: vi word list
  missing, layer 2 Latin-only")` duy nhất).
- `violation(original, replacement) -> str | None` (thứ tự `"empty"`, `"same"`, `"too_many_words"`, `"negation"`, `"number"`; dùng
  `app.text_vi.contains_phrase`, `app.orchestrator.utterance.words`) và `locate(text, original) -> tuple[int, int] | None`: như v1.

- [ ] **Step 1: Write the failing tests** — `test_violation_codes` (9 bộ tham số như v1), `test_locate_requires_one_whole_word_match`,
  và:

```python
@pytest.mark.skipif(not WORDS_PATH.exists(), reason="vi_words.txt chưa tải (scripts/fetch_vi_words.py)")
def test_kit_trap_words_are_vietnamese(): ...          # như v1
@pytest.mark.skipif(not WORDS_PATH.exists(), reason="...")
def test_word_list_shape_and_license(): ...            # 5_000..200_000 dòng, 2–4 âm tiết, chữ thường; LICENSE có "CC BY-SA 4.0", "https://", "sha256"

def test_missing_word_list_reports_unavailable(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(guard, "WORDS_PATH", tmp_path / "none.txt"); guard._load.cache_clear()
    assert not vi_words_available() and not is_vi_word("bản đồ")
    assert sum("vi word list missing" in r.message for r in caplog.records) == 1   # gọi 2 lần vẫn 1 dòng
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/asr_fix/test_guard.py -q` → FAIL.
- [ ] **Step 3: Implement**; chạy `.venv/bin/python scripts/fetch_vi_words.py --out app/asr_fix/data` (miễn phí);
  `git status --short ai-services/app/asr_fix/data` chỉ thấy `.gitignore`.
- [ ] **Step 4: Run** → PASS (cả hai test có `skipif` phải chạy, không skip, trên máy dev); toàn bộ 0 đỏ.
- [ ] **Step 5: Commit** `ai-services/app/asr_fix/guard.py ai-services/app/asr_fix/data/.gitignore ai-services/scripts/fetch_vi_words.py ai-services/Dockerfile ai-services/test/asr_fix/test_guard.py`
  — `feat(asr): luat chong doi nghia; danh sach tu tieng Viet tai luc build (khong commit)`.

### Task 5: Lớp 2 — dò chữ gần âm, và đo trên tech-test (không tốn tiền)

(đổi so với v1: kit 50 câu (thêm 10 câu dài có phủ định, bẫy và số); thêm luật "danh sách từ vắng → không thay chữ Việt"; còn lại giữ.)

**Model:** Sonnet.

**Files:** Create `app/asr_fix/phonetic.py`, `app/asr_fix/matcher.py`, `test/asr_fix/test_phonetic.py`, `test/asr_fix/test_matcher.py`;
Modify `evaluation/asr_fix/apply_fix.py` (`--layers 2`, `--replace-min`, `--suspect-min`); Create (commit)
`__document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-lop2.md`.

**Interfaces:** như v1 Task 5: `phonetic.keys(texts)`, `phonetic.similarity(a, b)`, `phonetic.letter_spellings(term)`;
`matcher.REPLACE_MIN = 0.80`, `SUSPECT_MIN = 0.60` *(Claude chọn, giá trị đầu)*; `Replacement`, `Suspect`, `MatchResult`,
`class Vocabulary(terms)`, `match(text, vocab, *, replace_min=REPLACE_MIN, suspect_min=SUSPECT_MIN) -> MatchResult`, luật 1–6 như v1.
Thêm vào luật 4: `not guard.vi_words_available()` → mọi cụm tiếng Việt chỉ có thể là `Suspect` (không bao giờ `Replacement`).

- [ ] **Step 1: Write the failing tests** — như v1 Task 5: `test_near_sound_terms_are_fixed` (6 bộ: "phát a pi"→FastAPI, "tê ra
  phom"→Terraform, "lăng chên"→LangChain, "Fast API"→FastAPI, "Postgre SQL"→PostgreSQL, "ét quy eo"→SQL), `test_trap_words_stay`
  (6 bộ), `test_ban_do_is_left_to_layer_3`, `test_negation_and_numbers_are_never_touched`,
  `test_other_real_technology_is_never_rewritten` (3 bộ), `test_punctuation_and_case_around_spans_are_kept`,
  `test_empty_vocabulary_is_a_noop`, `test_match_is_fast_after_warmup` (30 chữ, 60 thuật ngữ, lần 2 < 0,2 s), `test_letter_spellings`;
  thay/thêm:

```python
def test_kit_true_sentences_are_never_changed():   # 50 câu kit (cả 10 câu dài), từ vựng build_vocabulary của hồ sơ
    for row in kit:
        r = match(row["text"], vocab_of(row["profile"]))
        assert r.text == row["text"] and r.replacements == (), row["id"]

def test_missing_word_list_never_replaces_vietnamese(monkeypatch):
    monkeypatch.setattr(guard, "vi_words_available", lambda: False)
    assert match("Em dùng phát a pi", Vocabulary(["FastAPI"])).text == "Em dùng phát a pi"   # chỉ Suspect
    assert match("Em dùng Fast API", Vocabulary(["FastAPI"])).text == "Em dùng FastAPI"     # cụm Latin vẫn gộp
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/asr_fix/test_matcher.py test/asr_fix/test_phonetic.py -q` → FAIL.
- [ ] **Step 3: Implement.** Không đạt một ca thì sửa thuật toán, không sửa test; vẫn không đạt thì báo lại kèm điểm đo được.
- [ ] **Step 4: Run** → PASS; toàn bộ 0 đỏ.
- [ ] **Step 5: Đo.** `apply_fix --round lop2 --layers 2` trên `techtest` (nguồn Task 2) và `kit-text`. Quét `--replace-min` ∈ {0,75;
  0,80; 0,85; 0,90} trên nửa `tune`; chọn giá trị **nhỏ nhất** mà `negation = number = trap = 0` và `broke_correct` ≤ 2 % số thay thế
  *(Claude chọn)*; `kit-text` 0 thay đổi. Khác 0,80 thì sửa `REPLACE_MIN` kèm chú thích tên vòng. Báo cáo chỉ in nửa `test`.
- [ ] **Step 6: Commit** `ai-services/app/asr_fix/phonetic.py ai-services/app/asr_fix/matcher.py ai-services/test/asr_fix ai-services/evaluation/asr_fix/apply_fix.py ai-services/__document__/asr-sua-loi/ket-qua-*-lop2.md`
  — `feat(asr): lop 2 do chu gan am trong tu vung cua buoi`.

### Task 6: Lưu chữ gốc và thay thế trong dữ liệu buổi của Orchestrator

(đổi so với v1: ghi `asr_log` ở **cả hai** nhánh của `_spoke` (`in_closing` và chính); `_held_asr` xoá ở cả 3 chỗ xoá `_held`; route
`asr-log` chỉ có khi `ORCHESTRATOR_ASR_LOG_ROUTE=1` (quyết định 05/11), đọc bằng hàm riêng, không đổi tuple `_server_config` mà test
ghim; giới hạn cỡ `asr` trong body.)

**Model:** Sonnet viết; Opus review (hợp đồng, checkpoint, lời giữ I1).

**Files:**
- Modify: `app/contracts.py`, `app/orchestrator/fsm.py` (`_spoke`, `LIVE_FIELDS`, `_archive_attempt`), `app/orchestrator/sessions.py`,
  `app/orchestrator/serve.py` (`build_app`, `main`, hàm mới `_asr_log_route`), `docs/orchestrator/hop-dong-api.md` (bảng mục 4 dòng
  `candidate_spoke`, mục 3.6), `docs/orchestrator/de-xuat-be-fe.md` (mục 10, sau mục 9, trước "Việc phía AI lát 2")
- Test: `test/orchestrator/test_contracts.py`, `test/orchestrator/test_fsm_session.py`, `test/orchestrator/test_fsm_closing.py`,
  `test/orchestrator/test_sessions.py`, `test/orchestrator/test_serve.py`

**Interfaces:**
- `AsrReplacement(BaseModel)`: `original: str = Field(..., max_length=80)`, `replacement: str = Field(..., max_length=80)`,
  `layer: Literal["match", "llm"]`, `score: float | None = None`. `AsrSegment`: `raw: str = Field(..., max_length=4000)`,
  `replacements: list[AsrReplacement] = Field(default_factory=list, max_length=20)`. `AsrLogEntry`: `turn_index: int = Field(..., ge=0)`,
  `ts: float`, `segments: list[AsrSegment] = Field(..., min_length=1)` *(Claude chọn: giới hạn cỡ để một body lỗi không phình checkpoint)*.
- `CandidateSpoke.asr: list[AsrSegment] | None = Field(None, max_length=30)`; `InterviewContext.asr_log: list[AsrLogEntry] =
  Field(default_factory=list)` (thêm `"asr_log"` vào `LIVE_FIELDS`); `Attempt.asr_log: list[AsrLogEntry] = Field(default_factory=list)`,
  `_archive_attempt` truyền `asr_log=c.asr_log`. Không thêm vào `InspectorInput`.
- `fsm._log_asr(c: InterviewContext, e: CandidateSpoke) -> None`: `e.asr` khác rỗng → `c.asr_log.append(AsrLogEntry(turn_index=
  len(c.transcript.turns) - 1, ts=e.ts, segments=e.asr))`; gọi ngay sau khi thêm hoặc gộp lượt ở **cả hai** nhánh của `_spoke`. Gộp
  (`_merge_into_last`) thêm một mục cùng `turn_index`.
- `SessionStore._held_asr: dict[str, list[dict]]`: lúc giữ nối `event.get("asr") or []`; lúc áp lời giữ riêng (`first`) thì body có
  `asr` = phần giữ; lúc ghép vào đầu `candidate_spoke` kế thì `asr = held + (asr của sự kiện)`, rỗng → `None`; xoá ở `_take_held`, ở
  N3 trong `_deliver`, và mọi chỗ khác xoá `_held`. `SessionStore.asr_log(interview_id) -> dict` = `{"interview_id", "current":
  [mục + "text": nội dung lượt], "history": [[...] mỗi lần thử]}`.
- `serve._asr_log_route(env: Mapping[str, str]) -> bool` (`env.get("ORCHESTRATOR_ASR_LOG_ROUTE", "").strip() == "1"`);
  `build_app(store, *, glue=False, asr_log_route: bool = False, ...)`: route `GET /sessions/{interview_id}/asr-log` chỉ được đăng ký
  khi `asr_log_route`; không có buổi → 404.
- `de-xuat-be-fe.md` mục 10 "Yêu cầu BE cho chữ gốc lời ứng viên (sửa lỗi ASR)", bảng **Mã / Thay đổi / Vì sao / Tiêu chí nghiệm
  thu**: **B13** (`POST /{id}/transcript/append` nhận thêm `raw_content: str`, `asr_replacements: [{original, replacement, layer}]`,
  tuỳ chọn); **F13** (màn transcript của HR: nút xem "chữ gốc"); dòng "Việc phía AI sau B13".

- [ ] **Step 1: Write the failing tests** — như v1 Task 6 (`test_candidate_spoke_without_asr_is_unchanged`,
  `test_old_checkpoint_without_asr_log_loads`, `test_spoke_with_asr_logs_segments_under_its_turn`,
  `test_merge_appends_asr_entry_to_same_turn` (theo `test_merge_retracts_the_unsaid_reply`), `test_spoke_without_asr_adds_no_entry`,
  `test_reschedule_archives_asr_log` (theo `test_hr_reschedule_after_partial_keeps_the_plan_and_archives_the_attempt`),
  `test_held_line_keeps_its_asr_segments` (theo `test_two_early_lines_both_held`: `[A.raw, B.raw, C.raw]`, `store._held_asr == {}`),
  `test_held_line_applied_alone_keeps_asr` (theo `test_leaving_while_a_line_is_held_applies_it`)), thêm:

```python
def test_closing_turn_logs_asr():          # test_fsm_closing: in_closing, CandidateSpoke có asr -> asr_log[-1].turn_index đúng
async def test_held_asr_cleared_when_state_leaves_hold_states(store, clock):   # N3: _held và _held_asr cùng rỗng
def test_asr_body_size_is_capped():        # 31 đoạn -> ValueError; raw 4001 ký tự -> ValueError
def test_asr_log_route_off_by_default(client):          # build_app mặc định: GET .../asr-log -> 404 cả với buổi có thật
def test_asr_log_endpoint_when_enabled(client_asr):     # asr_log_route=True: current[0]["text"] == chữ đã sửa; id lạ -> 404
def test_asr_log_route_env():              # _asr_log_route({}) is False; {"ORCHESTRATOR_ASR_LOG_ROUTE": " 1 "} is True
```

- [ ] **Step 2: Run to verify it fails** —
  `.venv/bin/python -m pytest test/orchestrator/test_contracts.py test/orchestrator/test_fsm_session.py test/orchestrator/test_fsm_closing.py test/orchestrator/test_sessions.py test/orchestrator/test_serve.py -q` → FAIL.
- [ ] **Step 3: Implement**; trước khi viết mục 10, `grep -n "B13\|F13" docs/orchestrator/de-xuat-be-fe.md` → không dòng nào.
- [ ] **Step 4: Run** → PASS; Orchestrator suite xanh (test `_server_config` hiện có không đổi); kịch bản 28 `ĐẠT`.
- [ ] **Step 5: Commit** `ai-services/app/contracts.py ai-services/app/orchestrator/fsm.py ai-services/app/orchestrator/sessions.py ai-services/app/orchestrator/serve.py ai-services/test/orchestrator docs/orchestrator/hop-dong-api.md docs/orchestrator/de-xuat-be-fe.md`
  — `feat(orchestrator): luu chu goc va thay the ASR trong du lieu buoi (route dev); yeu cau BE B13/F13`.

### Task 7: `AsrFixer` và ống dẫn driver (chưa nối vào `stt_node`)

(đổi so với v1: tách nửa không đổi thời gian lượt ra khỏi v1 Task 7. `AsrFixer` thêm `in_flight` và trần tổng thời gian; bỏ
`debug_text`; `asr` của mảnh gộp đi trong danh sách song song `_merge_asr` vì `_merge_buf: list[str]` bị test ghim; lượt nối tiếp R4
(`merge=True` ở lần gửi đầu) cũng mang `asr`.)

**Model:** Sonnet viết; Opus review (worker ↔ Orchestrator, gộp mảnh S4/R4).

**Files:**
- Create: `app/asr_fix/fixer.py`, `test/asr_fix/test_fixer.py`
- Modify: `app/config.py` (`asr_fix_enabled`), `app/agents/interview/orchestrator_path.py` (`OrchestratorDriver`),
  `evaluation/asr_fix/apply_fix.py` (chạy qua `AsrFixer`)
- Test: `test/interview/unit/test_orchestrator_path.py` (`FakeClient` thêm `vocabulary`, `vocab_calls`)

**Interfaces:**
- `Settings.asr_fix_enabled: bool = False` `# (Claude chọn) tắt tới khi qua cổng (Task 12)`.
- `fixer.Corrector(Protocol)`: `async def propose(self, text: str, *, suspects: Sequence[Suspect], vocabulary: Sequence[str],
  question: str, earlier: Sequence[str]) -> list[AsrReplacement]`.
- `@dataclass(frozen=True) FixResult`: `text: str`, `segment: AsrSegment`, `suspects: int`, `llm: Literal["off", "skipped", "ok",
  "timeout", "error"]`, `llm_ms: int | None`, `total_ms: int`, `failed: bool = False`; `log_line() -> str` =
  `f"asr fix: {n} replaced, {suspects} suspect, llm {llm_ms} ms, {total_ms} ms total"` khi `ok`, còn lại `llm {llm}`; `failed` →
  `"asr fix: failed, {total_ms} ms total"`.
- `TOTAL_CAP_S = 1.0` *(Claude chọn: trần an toàn, quá thì giữ chữ gốc; Task 11 hạ trần tới giá trị nhỏ nhất không làm độ đúng tụt dưới 75 % — quyết định 10/11 "càng nhanh càng tốt")*. `class AsrFixer`: `__init__(self, *, corrector: Corrector | None =
  None, llm_timeout_s: float = 0.8, total_cap_s: float = TOTAL_CAP_S, clock: Callable[[], float] = time.perf_counter)`;
  `async set_vocabulary(terms)` (dựng `Vocabulary` bằng `asyncio.to_thread`, thay một lần); `terms: tuple[str, ...]`;
  `in_flight: int` (số lời gọi `fix` đang chạy; tăng ở đầu, giảm trong `finally`, kể cả khi bị huỷ);
  `async fix(self, text: str, *, question: str = "", earlier: Sequence[str] = ()) -> FixResult`. Luồng như v1 (từ vựng rỗng →
  `llm="off"`; `match` trong `to_thread`; có `corrector`, có `Suspect`, câu > 3 chữ → `wait_for(propose, llm_timeout_s)` trên chữ lớp 2;
  đặt bằng `locate`, không đặt được thì bỏ; timeout/lỗi → chữ lớp 2). Thêm: cả lời gọi bọc trong `wait_for(..., total_cap_s)`; quá trần
  hoặc lỗi bất kỳ ngoài lớp 3 → trả **chữ thô**, `failed=True`. `fix` không bao giờ raise (trừ `CancelledError`).
- `OrchestratorClient` không đổi thêm (Task 3). `OrchestratorDriver.__init__(..., on_vocabulary: Callable[[list[str]],
  Awaitable[None]] | None = None)`; `last_said: str = ""` (gán trong `_say` ngay trước `session.say`);
  `on_candidate_turn(self, text: str, asr: list[dict] | None = None)`; `_merge_asr: list[dict]` song song `_merge_buf` (nhánh giữ nối
  `asr or []`); `_send_turn(self, text, merge=False, asr=None)`: body đầu có khoá `"asr"` chỉ khi `asr`; body gộp mang `asr` của các
  mảnh giữ theo thứ tự (khoá chỉ có khi khác rỗng); `_drop_held` xoá cả hai. `refresh_vocabulary()` (`@_never_raise`): gọi
  `client.vocabulary`, `terms` khác lần trước → `await on_vocabulary(terms)`; lỗi → `logger.warning("vocabulary fetch failed: %s",
  type(exc).__name__)`, giữ cũ. Gọi (task nền, giữ tham chiếu trong `self._bg`) cuối `bootstrap`, và trong `_handle` lần đầu thấy
  `resp.get("state") == "in_coding"`. Không `on_vocabulary` → không gọi `client.vocabulary`.
- `apply_fix.py --layers 2` chạy qua `AsrFixer` (cùng đường code với worker); `added_ms = total_ms`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_fixer_without_vocabulary_passes_text_through():
    r = await AsrFixer().fix("em dùng phát a pi")
    assert r.text == "em dùng phát a pi" and r.segment.replacements == [] and r.llm == "off"
async def test_fixer_applies_layer_2_and_logs_counts():
    # set_vocabulary(["FastAPI"]); "em dùng phát a pi" -> "em dùng FastAPI"; segment.raw giữ chữ gốc
    assert re.fullmatch(r"asr fix: 1 replaced, 0 suspect, llm off, \d+ ms total", r.log_line())
async def test_slow_corrector_times_out_and_keeps_layer_2_text():   # propose ngủ 2 s, llm_timeout_s=0.05
    assert r.llm == "timeout" and r.total_ms < 500 and r.text == "xử lý bằng bản đồ trước"
async def test_corrector_error_is_swallowed():       # llm "error", chữ lớp 2
async def test_short_answer_never_calls_corrector(): # "Có ạ" -> llm "skipped", corrector.calls == 0
async def test_corrector_fix_applied_when_placeable():  # chỉ "bản đồ" -> "pandas" được đặt
async def test_fix_total_time_is_capped():           # match bị thay bằng hàm ngủ 2 s, total_cap_s=0.1 -> chữ thô, failed, total_ms < 400
async def test_in_flight_counts_running_fixes_and_resets_on_cancel():   # 2 fix song song -> 2; huỷ một -> về 0 sau cả hai
async def test_candidate_turn_sends_asr_field():
    assert client.events[0] == {"type": "candidate_spoke", "text": "t", "asr": [SEG]}
async def test_turn_without_asr_has_no_asr_key():
    assert client.events[0] == {"type": "candidate_spoke", "text": "t"}
async def test_merged_fragments_carry_their_asr():   # như test_turn_during_flight_is_merged_into_one_reply: body gộp asr == [B, C]
async def test_continuation_turn_carries_asr():      # như test_cut_within_window_merges_next_turn: body {"merge": True, "asr": [A]}
async def test_dropped_held_fragments_drop_their_asr():   # như test_failed_merge_send_plays_the_held_reply: _merge_asr == []
async def test_vocabulary_fetched_after_bootstrap_and_on_coding():  # bootstrap -> vocab_calls 1; in_coding -> 2; lần nữa -> vẫn 2
async def test_vocabulary_fetch_failure_keeps_old_terms():          # on_vocabulary không được gọi, không lỗi
async def test_last_said_tracks_spoken_line():
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/asr_fix/test_fixer.py test/interview/unit/test_orchestrator_path.py -q` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS; toàn bộ 0 đỏ (test gộp mảnh hiện có không sửa); kịch bản 28 `ĐẠT`. `apply_fix --round lop2 --layers 2`
  trên nửa `test`: số **trùng** Task 5.
- [ ] **Step 5: Commit** `ai-services/app/asr_fix/fixer.py ai-services/app/config.py ai-services/app/agents/interview/orchestrator_path.py ai-services/evaluation/asr_fix/apply_fix.py ai-services/test`
  — `feat(asr): AsrFixer (tran thoi gian, dem dang chay) va ong dan asr/tu vung trong driver`.

### Task 8: Nối `AsrFixer` vào `stt_node` / `deliver_turn` (thời gian lượt, G2-C, log)

(đổi so với v1: viết lại phần nối. (1) Lọc câu bịa trên chữ **thô** trước khi sửa *(Claude chọn, lệch thiết kế §3, xem mục cuối)*;
(2) `on_text` chỉ gọi sau khi sửa; (3) thời gian sửa cộng vào `stt_in_flight` nên `has_pending_turn` đúng cả khi quá cửa sổ yên 3 s;
(4) danh sách đoạn lấy trong `deliver_turn` (cả lượt do nhắc nhở G2 commit), lọc bỏ đoạn của lượt đã bị LiveKit xoá; (5) không
`fixer` thì `on_turn(text)` như HEAD, không sửa fake; (6) dòng `stt final` vẫn ghi trước khi sửa; (7) không cờ in chữ.)

**Model:** Sonnet viết; **Opus review bắt buộc** (thời gian lượt, G2/G2-C, R4b).

**Files:**
- Modify: `app/agents/interview/agent.py` (`OrchestratorVoiceAgent`, `_run_orchestrator_session`, hàm mới `_build_asr_fixer`)
- Test: `test/interview/integration/test_orchestrator_wiring.py`, `test/interview/unit/test_orchestrator_path.py`

**Interfaces:**
- `_build_asr_fixer(language: str | None) -> AsrFixer | None`: `None` trừ khi `settings.asr_fix_enabled` và ngôn ngữ đúng `vi`.
- `OrchestratorVoiceAgent.__init__(self, on_turn, on_drop=None, on_empty=None, on_text=None, on_drop_turn=None, *, fixer: AsrFixer |
  None = None, last_question: Callable[[], str] = lambda: "")`. `on_turn` được gọi `on_turn(text)` khi không có `fixer`,
  `on_turn(text, asr)` khi có.
- `stt_node`, với FINAL có chữ (thứ tự cố định): `meter.final(len(raw))` → `is_hallucination(raw)` (bỏ như hôm nay, **không** gọi
  `fix`) → có `fixer`: `result = await fixer.fix(raw, question=last_question(), earlier=<chữ đã sửa các đoạn trước trong
  self._segments>)`; thay chữ của sự kiện (`dataclasses.replace` cho `SpeechEvent`/`SpeechData`; sự kiện `str` thay chuỗi); nối
  `_Seg(fixed=result.text, segment=result.segment)` vào `self._segments`; `logger.info(result.log_line())` → `on_text` → `yield`.
  Không `fixer`: y như HEAD. Generator tuần tự nên thứ tự sự kiện giữ nguyên; sự kiện tới sau một FINAL (START/END của đoạn kế)
  chờ bước sửa của FINAL đó (≤ `TOTAL_CAP_S`), nên dòng `vad segment` của đoạn kế có thể lệch tới 1 s: chấp nhận, ghi chú thích
  *(Claude chọn: không tách luồng, tránh đảo thứ tự FINAL)*. Âm thanh và STT của đoạn kế vẫn chạy song song trong `StreamAdapter`.
- `deliver_turn(text)`: đầu tiên `segs = self._take_segments(text)` (lấy và xoá cả danh sách; giữ các đoạn có `seg.fixed` khác rỗng
  và nằm trong `text`, theo thứ tự) *(Claude chọn: LiveKit không báo khi xoá lượt)*; câu bịa cả lượt → bỏ như hôm nay; có `fixer`:
  `asr = [s.segment.model_dump(mode="json") for s in segs]` khi có ít nhất một thay thế, không thì `None`; log
  `f"asr fix turn: {len(segs)} segments, last {ms} ms"` (`ms` = `total_ms` của đoạn cuối, dùng cho Task 13); tạo task `on_turn(text, asr)`.
- `_run_orchestrator_session`: `fixer = _build_asr_fixer(config.language)` **trước** `OrchestratorDriver(...)`;
  `stt_in_flight=lambda: _stt_in_flight(driver.session) + (fixer.in_flight if fixer is not None else 0)`; driver nhận
  `on_vocabulary=fixer.set_vocabulary` khi có `fixer`; có `fixer` thì khởi động G2P (`await asyncio.to_thread(phonetic.keys,
  ["khởi động"])`) trước `session.start`; `on_turn(text, asr=None)` ghi transcript BE bằng chữ đã sửa rồi
  `await driver.on_candidate_turn(text, asr)`; `OrchestratorVoiceAgent(..., fixer=fixer, last_question=lambda: driver.last_said)`.

- [ ] **Step 1: Write the failing tests** (fake fixer: `fix` chờ một `asyncio.Event` để giữ khe sửa mở, thay `" phát a pi"` → `" FastAPI"`)

```python
async def test_stt_node_without_fixer_is_unchanged():        # test stt_node hiện có (345, 367, 388, 398, 1499) chạy y nguyên
async def test_stt_node_drops_hallucination_before_fixing(monkeypatch):   # FINAL bịa -> fixer.calls == 0, on_drop 1 lần
async def test_stt_node_yields_fixed_text_and_logs_counts_only(monkeypatch, caplog):
    # finals == [" FastAPI"]; có dòng "asr fix:"; không record nào chứa "FastAPI", "phát"
async def test_meter_final_logged_before_fix(monkeypatch, caplog):  # "stt final" đứng trước "asr fix:"
async def test_on_text_fires_after_the_fix(monkeypatch):     # thứ tự: fix_start, fix_end, on_text, yield
async def test_fix_counts_as_stt_in_flight(monkeypatch):     # lambda stt_in_flight của wiring: 1 khi fix đang chờ, 0 sau / sau huỷ
async def test_pending_turn_stays_true_while_fixing_past_the_quiet_window():
    # driver: user_speaking False, user_stopped_at = now - 5 s (quá 3 s), stt_in_flight = lambda: fixer.in_flight
    # trong khe sửa: has_pending_turn() is True; sau khi yield (note_user_text): vẫn True (turn_has_text); sau deliver -> False
async def test_reminder_deferral_waits_for_a_slow_fix(monkeypatch, caplog):
    # rig của test_c_deferral_is_bounded: tín hiệu nhắc nhở tới lúc fix đang chờ 1 s -> "deferred", rồi "after deferral (... turn_done)"
    # chỉ sau khi lượt đã sửa được deliver; on_turn nhận chữ đã sửa; không commit G2
async def test_deliver_turn_carries_asr_only_when_something_changed():  # có thay thế -> (text, [seg]); không -> (text, None)
async def test_committed_turn_carries_its_asr(monkeypatch):  # G2: on_committed_turn=voice.deliver_turn mang asr của đoạn đã yield
async def test_stale_segments_of_a_cleared_turn_are_not_sent():   # đoạn "A" yield, lượt bị xoá; lượt sau "B" -> asr chỉ có B
async def test_hallucinated_turn_clears_segments():          # lượt bịa bị bỏ; lượt sau không mang đoạn cũ
async def test_fixer_failure_passes_raw_text(monkeypatch):   # fix trả failed -> chữ thô, stt_node chạy tiếp
def test_asr_fixer_only_for_vi_with_flag_on(monkeypatch):    # tắt -> None; bật: "vi"/" VI " -> AsrFixer; "en", "vi-VN", None -> None
async def test_orchestrator_path_wires_the_fixer(monkeypatch):   # theo test_g2_orchestrator_path_wires_the_pending_turn: cờ bật -> voice có fixer, driver có on_vocabulary
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/interview -q` → FAIL (chỉ test mới).
- [ ] **Step 3: Implement** theo Interfaces.
- [ ] **Step 4: Run** → PASS; toàn bộ 0 đỏ, **không sửa test hiện có** (kể cả `test_c_*`, `test_g2_*`, 4 fake `on_turn(text)`);
  kịch bản 28 `ĐẠT`.
- [ ] **Step 5: Opus review** theo Review Focus 2, 3, 5; sửa theo review, chạy lại Step 4.
- [ ] **Step 6: Commit** `ai-services/app/agents/interview/agent.py ai-services/test/interview`
  — `feat(interview): sua loi ASR trong stt_node sau loc cau bia, tinh vao stt_in_flight (co tat mac dinh)`.

### Task 9: Lớp 1 — prompt Whisper theo buổi (có cổng benchmark, tốn tiền)

(đổi so với v1: test đi qua `ProbedSTT` (đúng đối tượng `session.stt`); `run_stt.py` gọi đúng endpoint/model của Task 0 và tự giãn
nhịp theo giới hạn 20 request/phút của Groq; bản chép ghi hash HEAD lúc chép.)

**Model:** Sonnet.

**Files:**
- Create: `app/asr_fix/prompt.py`, `test/asr_fix/test_prompt.py`, `evaluation/asr_fix/stt_call.py` (chép `transcribe`, `_multipart`,
  `_retry_after`, `read_env` từ `evaluation/stt/run_groq.py`), `evaluation/asr_fix/run_stt.py`, `evaluation/asr_fix/tests/test_run_stt.py`
- Modify: `app/config.py`, `app/agents/interview/agent.py` (`on_vocabulary` cập nhật cả prompt STT), `test/interview/integration/test_orchestrator_wiring.py`
- Create (commit): `__document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-lop1.md`

**Interfaces:** như v1 Task 8: `PROMPT_BUDGET = 200`; `estimate_tokens(text) = len(text.encode("utf-8")) // 2 + 1`; `LIST_FRAME =
"Phỏng vấn tuyển dụng IT. Thuật ngữ: {terms}."`; `NATURAL_FRAME = "Trong buổi phỏng vấn, ứng viên nói về {terms}."`;
`build_whisper_prompt(terms, style, budget=PROMPT_BUDGET) -> str`; `Settings.asr_fix_whisper_prompt: Literal["off", "list",
"natural"] = "off"`; trong `_run_orchestrator_session` (chỉ khi có `fixer`) `on_vocabulary(terms)` = `fixer.set_vocabulary(terms)`
rồi, khi kiểu khác `off`, `session.stt.update_options(prompt=build_whisper_prompt(terms, style))`.
`run_stt.py --round R --set kit|techtest --prompt off|list|natural [--model ID] [--base-url-env NAME] [--key-env NAME] [--rpm 20]
[--dry-run] [--limit N]`: mặc định `whisper-large-v3`, `STT_VI_BASE_URL`, `STT_VI_API_KEY`; giãn ≥ 60/`rpm` s giữa request; ghi
`runs/<R>/<set>-<model>-<prompt>.jsonl`; chạy tiếp được khi bị ngắt; không in khoá; in ước tính, `guard_budget`, ghi sổ.

- [ ] **Step 1: Write the failing tests** — `test_prompt_frames_exact`, `test_prompt_respects_budget_and_priority`,
  `test_empty_terms_give_empty_prompt`, `test_estimate_is_conservative` (tokenizer trong cache HF, không có thì skip),
  `test_run_stt_dry_run_spends_nothing`, và:

```python
async def test_prompt_update_reaches_transcription_request():
    # ProbedSTT(openai.STT(model="whisper-large-v3", language="vi", client=<fake AsyncClient ghi kwargs>))
    # probe.update_options(prompt="P"); await probe.recognize(<AudioFrame 16 kHz>)
    assert fake.kwargs["prompt"] == "P"
async def test_vocabulary_updates_stt_prompt_only_when_enabled():  # "list" -> update_options 1 lần đúng prompt; "off" -> không gọi
def test_run_stt_paces_requests(tmp_path):   # --rpm 20, 3 dòng, sleep giả -> 2 lần chờ ≥ 3,0 s
```

- [ ] **Step 2–4:** FAIL → implement → PASS; toàn bộ 0 đỏ.
- [ ] **Step 5: Đo (tốn tiền, người dùng duyệt).** Vòng `lop1`, đủ 508 câu tech-test, `off`/`list`/`natural` (chạy lại `off` cùng
  vòng). `--dry-run` trước: Groq ≈ 3 × 508 × 10 s tính phí ≈ **0,47 USD**, ≥ 77 phút ở 20 request/phút (endpoint tự host: 0 USD, ghi
  rõ). Rồi `apply_fix --layers none` và `--layers 2` trên từng bản, chấm, báo cáo `lop1`.
- [ ] **Step 6: Cổng.** Một kiểu đạt khi, cùng vòng: độ đúng thuật ngữ (150 câu có nhãn) ≥ `off` + 3 điểm *(Claude chọn)* **và** WER
  (508 câu) ≤ `off` + 1 điểm. Ghi kiểu tốt nhất hoặc "bỏ lớp 1"; mặc định vẫn `off`.
- [ ] **Step 7: Commit** `ai-services/app/asr_fix/prompt.py ai-services/app/config.py ai-services/app/agents/interview/agent.py ai-services/evaluation/asr_fix ai-services/test ai-services/__document__/asr-sua-loi/ket-qua-*-lop1.md`
  — `feat(asr): lop 1 prompt Whisper theo tu vung cua buoi (tat mac dinh), so do tech-test`.

### Task 10: Lớp 3 — LLM nhỏ sửa theo ngữ cảnh, chọn model bằng đo (tốn tiền)

(đổi so với v1: bộ sạch là 50 câu kit; khoá mặc định theo kết quả Task 0; còn lại giữ.)

**Model:** Sonnet.

**Files:** như v1 Task 9 (`app/asr_fix/llm_fix.py`, `test/asr_fix/test_llm_fix.py`, `evaluation/asr_fix/llm_bench.py`,
`evaluation/asr_fix/tests/test_llm_bench.py`; Modify `app/config.py`, `app/agents/interview/agent.py` (`_build_asr_fixer` dựng
`LlmCorrector` khi có model); Create (commit) `__document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-lop3.md`).

**Interfaces:** như v1 Task 9: `LlmFix`, `LlmFixReply` (≤ 5 thay thế), `SYSTEM_PROMPT`, `build_messages(...)`, `validate_fixes(text,
fixes, vocabulary, *, vi_fixes)`, `class LlmCorrector(client, *, vi_fixes=False, interview_id=None)` (`propose` =
`asyncio.to_thread(client.call, "asr_fix", messages, LlmFixReply, interview_id=...)` rồi `validate_fixes`), `build_llm_client(settings)
-> LlmClient | None` (`log_content=False`, `temperature=0.0`, `max_tokens=200`, `timeout_s = asr_fix_llm_timeout_s + 1.0`). Setting:
`asr_fix_llm_model: str = ""`, `asr_fix_llm_base_url: str = "https://api.groq.com/openai/v1"`, `asr_fix_llm_api_key_env: str =
"STT_VI_API_KEY"` (Task 0 ra khoá không phải Groq → đặt mặc định `"OPENROUTER_API_KEY"` và base URL OpenRouter, ghi lý do),
`asr_fix_llm_json_mode: Literal["schema", "object"] = "object"`, `asr_fix_llm_timeout_s: float = 0.8`,
`asr_fix_llm_price_in_per_m: float = 1.0`, `asr_fix_llm_price_out_per_m: float = 1.0`, `asr_fix_llm_budget_usd: float = 0.05`,
`asr_fix_vi_fixes: bool = False`.

**Việc đo (`llm_bench.py`):** như v1 Task 9 mục 1–8 (danh sách model miễn phí; shortlist ≤ 9; bộ đáng ngờ ≤ 120 dòng nửa `test`;
**bộ sạch = 50 câu kit viết đúng**; pha A sàng p95 ≤ 0,8 s và JSON hỏng ≤ 10 %; pha B qua `AsrFixer` thật; luật chọn: p95 ≤ 0,8 s, bộ
sạch 0 thay đổi, `violations` = 0, độ đúng thuật ngữ ≥ lớp 2 + 3 điểm; `vi_fixes` chỉ đề xuất khi WER giảm ≥ 0,5 điểm). Ước tính ≈
680 lần gọi ≤ **0,30 USD**.

- [ ] **Step 1: Write the failing tests** — như v1 Task 9: `test_llm_fixes_that_cannot_be_placed_are_dropped`,
  `test_llm_fix_must_be_a_vocabulary_term_unless_vi_fixes`, `test_llm_cannot_touch_negation_or_numbers`,
  `test_messages_carry_question_suspects_and_vocabulary`, `test_corrector_uses_structured_reply` (fake theo
  `test/orchestrator/llm_fakes.py`: agent `"asr_fix"`, `log_content False`), `test_no_model_means_no_corrector`,
  `test_shortlist_rule`, `test_decision_rule`, `test_bench_dry_run_spends_nothing`. Giá trị ghim như v1.
- [ ] **Step 2–4:** FAIL → implement → PASS; toàn bộ 0 đỏ.
- [ ] **Step 5: Đo (tốn tiền, người dùng duyệt)**; báo cáo `lop3`: bảng ứng viên, model chọn (id, base_url, json_mode, giá) hoặc
  "không model nào đạt". Mặc định vẫn tắt.
- [ ] **Step 6: Commit** `ai-services/app/asr_fix/llm_fix.py ai-services/app/config.py ai-services/app/agents/interview/agent.py ai-services/evaluation/asr_fix ai-services/test/asr_fix ai-services/__document__/asr-sua-loi/ket-qua-*-lop3.md`
  — `feat(asr): lop 3 LLM nho sua theo ngu canh (tat mac dinh), do chon model`.

### Task 11 — CẦN BẢN GHI ÂM: đo trên giọng người dùng + tech-test, chọn cấu hình (cờ vẫn tắt)

(đổi so với v1: 1 người nói (`nguoi1`, 50 câu) thay 3 người × 40 câu (quyết định 10/11); bỏ chỉnh ngưỡng kiểu bỏ-một-người: ngưỡng
chỉ chỉnh trên nửa `tune` của tech-test, giọng người dùng là bộ giữ riêng; **không** bật cờ ở task này.)

**Model:** Sonnet.

**Files:** Create `__document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-ghi-am.md`; Modify `app/asr_fix/matcher.py` (chỉ khi ngưỡng đổi).

Điều kiện bắt đầu: `kit_rows` đếm đủ 50 dòng của `nguoi1`.

- [ ] **Step 1: Kiểm dữ liệu** — `python3 evaluation/asr_fix/kit/check_kit.py` → `OK`; `kit_rows` = 50 dòng `nguoi1`. Thiếu → dừng, báo.
- [ ] **Step 2: STT (tốn tiền, người dùng duyệt)** — vòng `ghi-am`: kit `off` + kiểu lớp 1 đạt ở Task 9 (nếu có). `--dry-run`:
  40 câu ngắn × 10 s + 10 câu dài × ~40 s ≈ 800 s mỗi kiểu ≈ **0,05 USD** cho 2 kiểu.
- [ ] **Step 3: Sửa** — cùng vòng, trên kit và trên bản chép tech-test của Task 9 (không gọi STT lại): thô; lớp 2; lớp 1 + 2; lớp 2 + 3
  (model Task 10, nếu có); lớp 1 + 2 + 3. Lớp 3 ≈ 330 lần gọi ≤ **0,12 USD** (in ước tính, duyệt).
- [ ] **Step 4: Chấm và cổng** (theo `kind`, gồm `long`). Cấu hình đạt khi, cùng vòng, trên **cả** kit lẫn nửa `test` tech-test: độ đúng
  thuật ngữ ≥ **75 %**; WER ≤ thô + **1 điểm**; `added_ms` p95 < **1000 ms**; `negation = number = trap = 0`; `broke_correct` ≤ 2 % số
  thay thế và từng ca được người dùng duyệt (`runs/ghi-am/review.jsonl`, không commit); câu `trap`/`negation`/`short` của kit có
  `broke_correct = 0`.
- [ ] **Step 4b: Chọn cấu hình (quyết định 10/11)** — trong các cấu hình đạt Step 4, chọn cái có `added_ms` p95 **nhỏ nhất** (hoà thì p50, rồi độ đúng). Lớp 3 (LLM) chỉ được chọn khi không cấu hình nào không có LLM đạt 75 %. Rồi hạ `TOTAL_CAP_S` / `llm_timeout_s` theo bậc 0,1 s tới giá trị nhỏ nhất mà cấu hình đó vẫn đạt; in bảng độ đúng theo từng trần.
- [ ] **Step 5: Ngưỡng** — giữ `REPLACE_MIN`/`SUSPECT_MIN` của Task 5 nếu đạt. Trượt vì ngưỡng thì chỉnh lại **chỉ trên nửa `tune`**,
  rồi đo lại kit và nửa `test` (không chỉnh trên kit); in cả hai bộ số.
- [ ] **Step 6: Báo cáo `ghi-am`** — cấu hình được đề xuất (cờ và giá trị) hoặc "không cấu hình nào đạt"; "Lưu ý": 1 người nói, đọc
  câu soạn sẵn (không nói tự nhiên), micro/phòng, mạng của phép đo độ trễ, model STT thật, tech-test CC BY-NC.
- [ ] **Step 7: Commit** `ai-services/app/asr_fix/matcher.py ai-services/__document__/asr-sua-loi/ket-qua-*-ghi-am.md`
  — `data(asr): do lop sua loi tren giong nguoi dung va tech-test, chon cau hinh`.

### Task 12: Cổng bộ live, bật cờ, `ket-qua.md`, buổi thật

(đổi so với v1: task mới cho quyết định 10/11 số 2. Baseline live `bd85fa5` đã cũ và có `lost_turns = 1` (S4), nên chạy cờ tắt và cờ
bật **cùng HEAD**; `leaked_chars` mở rộng sang chữ gốc; chỉ bật cờ khi qua cổng; phần "chốt cờ" và "buổi thật" của v1 Task 10 chuyển
về đây.)

**Model:** Sonnet viết; **Opus review** kết quả cổng trước khi đổi mặc định.

**Files:**
- Modify: `evaluation/live_session/metrics.py`, `evaluation/live_session/checkpoint_dump.py` (đọc `asr_log` nếu có),
  `evaluation/live_session/tests/test_metrics.py`
- Create: `evaluation/asr_fix/compose-asr-on.yml`, `test/asr_fix/test_defaults.py`, `__document__/asr-sua-loi/ket-qua.md`
- Modify: `app/config.py` (mặc định theo kết quả)

**Interfaces:**
- `metrics.py`: mẫu log mới `"asr_fix": r"^asr fix: (?:(\d+) replaced, (\d+) suspect, llm (\S+)(?: ms)?, (\d+) ms total|failed, (\d+) ms total)"`,
  `"asr_turn": r"^asr fix turn: (\d+) segments, last (\d+) ms"`; số so sánh mới: `asr_fix ms p50 / p95`, `asr_fix llm ok / timeout /
  error / failed`, `asr replaced`. `leaked_chars(history, events, raw_texts=())`: thêm các `segments[].raw` của `asr_log` trong
  checkpoint vào tập câu cần dò (cùng luật 3-gram). Không có `asr_log` → như cũ (baseline cũ chấm lại vẫn ra đúng số).
- `compose-asr-on.yml`: chỉ khối `services.interview-agent.environment` (`ASR_FIX_ENABLED: "true"` và các `ASR_FIX_*` của cấu hình
  Task 11) và `services.orchestrator.environment.ORCHESTRATOR_ASR_LOG_ROUTE: "1"`. Dùng:
  `docker compose -f docker-compose.yml -f docker-compose.override.yml -f ai-services/evaluation/asr_fix/compose-asr-on.yml up -d interview-agent orchestrator`
  (ghi `-f` thì override mặc định phải ghi rõ). Cờ tắt: lệnh `up -d` thường *(đến `d4c09d2`; sau khi bật mặc định, cờ tắt dùng `compose-asr-off.yml`)*.

- [ ] **Step 1: Write the failing tests** (`evaluation/live_session/tests/test_metrics.py`)

```python
def test_asr_fix_lines_are_counted():       # 3 dòng "asr fix:" (ok 420 ms, timeout, failed) + 1 "asr fix turn:" -> p50/p95, đếm đúng
def test_raw_asr_text_in_logs_counts_as_leak():   # chữ gốc khác chữ đã sửa, 3-gram của chữ gốc trong log -> leaked_chars > 0
def test_old_evidence_without_asr_log_scores_the_same():   # bằng chứng không có asr_log -> leaked_chars như hàm cũ
```

- [ ] **Step 2–4:** FAIL → implement → PASS; `evaluation/live_session/tests` 46 + 3 passed.
- [ ] **Step 5: Ước tính (người dùng duyệt).** 4 lượt × (phiên A + B) ≈ 4 × 0,026 ≈ **0,11 USD** tiền LLM phỏng vấn (theo baseline)
  + lớp 3 theo `logs/llm-calls.jsonl`; `guard_budget` và ghi sổ `evaluation/asr_fix/runs/cost-ledger.jsonl`.
- [ ] **Step 6: Chạy cùng HEAD** (`git rev-parse --short HEAD` in vào báo cáo): cờ tắt `run --tag asr-off1`, `asr-off2`; cờ bật (file
  chồng) `run --tag asr-on1`, `asr-on2`; `report asr-off1 asr-off2 asr-on1 asr-on2` → `evaluation/live_session/runs/<ngày>-<head>.md`.
  Lượt hỏng vì bot/hạ tầng (theo RULING của bộ live) thì chạy lại lượt đó, ghi rõ.
- [ ] **Step 7: Cổng** *(Claude chọn, cố định trước khi chạy)*. Đạt khi **tất cả**:
  1. Sáu chỉ số phải bằng 0 (`lost_turns`, `double_replies`, `wrong_move_ons`, `ended_by_error`, `log_errors`, `leaked_chars` có chữ
     gốc): mỗi lượt cờ bật ≤ lượt cờ tắt tốt nhất; chỉ số bằng 0 ở cả hai lượt cờ tắt phải bằng 0 ở cả hai lượt cờ bật; `leaked_chars`
     = 0 ở mọi lượt cờ bật.
  2. Kịch bản: không kịch bản nào đạt ở cả hai lượt cờ tắt mà trượt ở một lượt cờ bật.
  3. Độ trễ (gộp 2 lượt mỗi cấu hình): `reply_start_s` và `answered_in_s` p50 tăng ≤ **0,3 s**, p95 tăng ≤ **1,0 s**; `asr_fix ms`
     p95 < **1000**; `stt ms` p50 tăng ≤ 15 % (lớp 1 làm prompt dài hơn).
  4. Log có ≥ 1 dòng `asr fix:` mỗi phiên cờ bật (lớp sửa thật sự chạy) và 0 dòng `asr fix: failed`.
  Trượt → không đổi mặc định; ghi nguyên nhân vào `ket-qua.md`; sửa trong task mới rồi chạy lại Step 6.
- [ ] **Step 8: Bật cờ** (chỉ khi Step 7 đạt): `app/config.py` đặt mặc định đúng cấu hình đã qua cổng (`asr_fix_enabled = True`,
  `asr_fix_whisper_prompt`, `asr_fix_llm_*`, `asr_fix_vi_fixes`). `test_defaults_match_ket_qua` ghim đúng các giá trị này.
- [ ] **Step 9: `ket-qua.md`** — bảng tóm tắt (Task 5, 9, 10, 11), bảng cổng live (cờ tắt / cờ bật, cùng HEAD), quyết định cờ và lý do,
  chi phí thật (sổ), liên kết báo cáo vòng; "Lưu ý" như Task 11 + cỡ mẫu nhỏ của bộ live (p95 gần giá trị lớn nhất).
- [ ] **Step 10: Run** toàn bộ 0 đỏ, kịch bản 28 `ĐẠT`. **Commit**
  `ai-services/evaluation/live_session ai-services/evaluation/asr_fix/compose-asr-on.yml ai-services/app/config.py ai-services/test/asr_fix/test_defaults.py ai-services/__document__/asr-sua-loi`
  — `feat(asr): cong bo live (co tat/bat cung HEAD), bat lop sua loi ASR; ket qua`.
- [ ] **Step 11: Buổi thật (người dùng chạy)** — một buổi tiếng Việt với mặc định mới. Ghi các dòng `asr fix:` / `asr fix turn:` (p95),
  đối chiếu `GET /sessions/{id}/asr-log` (máy dev), ca agent hỏi lạc đề vì thuật ngữ sai. Chép vào `ket-qua.md` cùng kết luận điều
  kiện Task 13; commit `docs(asr): buoi that sau khi bat lop sua loi`.

### Task 13 (có điều kiện): Chia đoạn nhỏ hơn để giấu thời gian sửa với câu dài

(đổi so với v1: điều kiện thêm chi phí và giới hạn request STT; phối hợp với nghiên cứu câu bịa (`stt-cau-bia/nghien-cuu.md`, cách B
chỉnh cùng `silero.VAD.load`); đo lại cả bộ live.)

**Model:** Sonnet viết; **Opus review** (thời gian lượt, VAD).

**Kích hoạt khi một trong ba điều đúng** (trên kit ở Task 11 hoặc ≥ 2 buổi thật, mỗi nguồn ≥ 30 lượt): (a) p95 của `last` trong
`asr fix turn:` > 1000 ms; (b) lớp 3 quá hạn > 20 % số đoạn có gọi và trung vị độ dài âm thanh các đoạn đó ≥ 6 s; (c) người dùng thấy
chờ lâu sau câu dài và log các lượt đó cho thấy (a) hoặc (b). Không kích hoạt → ghi "Task 13 không kích hoạt" kèm số vào
`ket-qua.md`, không viết code. Trước khi làm: ước tính số request STT thêm mỗi lượt × 10 s tính phí tối thiểu và đối chiếu giới hạn
20 request/phút; nếu nghiên cứu câu bịa đã đổi tham số VAD thì đo trên cấu hình đó.

**Files:** Modify `app/config.py`, `app/agents/interview/agent.py` (`_build_orchestrator_session`). Test:
`test/interview/integration/test_orchestrator_wiring.py`.

**Interfaces:** `Settings.orchestrator_vad_min_silence_s: float = 0.55` (bằng mặc định của silero trong livekit-plugins-silero đã cài,
nên không đổi hành vi tới khi đặt env); `silero.VAD.load(min_speech_duration=settings.orchestrator_vad_min_speech_s,
min_silence_duration=settings.orchestrator_vad_min_silence_s)`. Tham số VAD khác (nếu nghiên cứu câu bịa thêm) là setting riêng.

- [ ] **Step 1: Write the failing test** — sửa có chủ đích `test_orchestrator_session_vad_drops_short_blips`: `vad_kwargs ==
  {"min_speech_duration": 0.25, "min_silence_duration": 0.55}`.
- [ ] **Step 2–4:** FAIL → implement → PASS; Worker suite xanh.
- [ ] **Step 5: Đo** — buổi thật với `ORCHESTRATOR_VAD_MIN_SILENCE_S=0.4` so với 0,55: `asr fix turn:` (số đoạn mỗi lượt, `last` p95),
  WER kit ghi lại (nếu ghi thêm), và **một lượt bộ live** mỗi giá trị theo luật cổng Task 12 Step 7 (tốn tiền: dry-run, duyệt, sổ).
  Chỉ đổi mặc định khi (a)/(b) hết, WER không tăng quá 1 điểm và cổng live đạt. Ghi vào `ket-qua.md`.
- [ ] **Step 6: Commit** — `feat(interview): nguong ngung VAD cho chia doan (co dieu kien, Task 13)`.

---

## Sau plan

- **Sau B13:** worker gửi `raw_content` + `asr_replacements` cùng lượt transcript; Inspector vẫn đọc chữ đã sửa.
- **Thuật ngữ IT tiếng Việt** (quyết định 10/11 số 3): thêm câu và thuật ngữ vào kit sau, theo cùng định dạng `cau-ghi-am.jsonl`;
  `check_kit.py` kiểm.
- **Buổi tiếng Anh:** cùng `app/asr_fix`, cần bộ đo riêng.
- **Ngưỡng và từ vựng:** đọc `asr-log` của các buổi thật đầu tiên để thêm ca vào `test_matcher.py`, không thêm vào danh sách từ.
- **Nghiên cứu câu bịa:** nếu chọn đổi bộ lọc trong `stt_node` (cách C/D), giữ thứ tự của Task 8: lọc trên chữ thô, rồi sửa.

## Quyết định người dùng

**05/11/2026 (giữ):**
- Chi phí benchmark: duyệt một lần, trần 2 USD; trước mỗi lượt in ước tính và ghi sổ; sắp chạm trần thì dừng hỏi.
- Chỉ bắt đầu code sau khi chạy thử thật Đợt 2 xong. *(Claude chọn 10/11: coi là đã đạt, vì đã có baseline live 10/11; người dùng
  phản đối thì dừng ở Task 0.)*
- Claude chọn (người dùng chưa phản đối): không commit danh sách từ tiếng Việt (Task 4); endpoint `asr-log` chỉ bật trên máy dev
  (Task 6); khoá lớp 3 dùng khoá đã có trong `.env` (Task 10); Claude gắn nhãn 150 câu tech-test, người dùng kiểm 20 câu (Task 2).

**10/11/2026:**
1. Ghi âm: giọng người dùng (1 người) + bộ công khai `vi-asr-tech-test`, thay 3 người (Task 0, 11).
2. Bộ live `evaluation/live_session` là cổng cuối trước khi bật bất kỳ cờ nào: các lỗi phải bằng 0 như cũ, độ trễ không tệ đi so
   với baseline (Task 12).
3. Dùng lại kit hiện có (50 câu / 80 thuật ngữ); thuật ngữ IT tiếng Việt thêm sau (Sau plan).
4. Mục tiêu không đổi: độ đúng thuật ngữ ≥ 75 % (từ 60,7 %), thêm p95 < 1 s mỗi lượt; các lớp 1, 2, 3, 3b (có điều kiện).
5. Sonnet viết code; Opus review các task thời gian / nhiều thành phần (Global Constraints).

**10/11/2026 (chiều, người dùng trả lời):**
6. STT tiếng Việt khi phỏng vấn thật: **Groq `whisper-large-v3`** (như `.env` máy dev). Mọi phép đo và tinh chỉnh theo model này.
7. Lọc câu bịa **trước**, rồi mới sửa (Task 8) — đã duyệt, thay thứ tự của thiết kế §3.
8. Danh sách từ tiếng Việt **tải lúc build image**, không commit (Task 4) — đã duyệt.
9. Độ trễ: **càng nhanh càng tốt**, không lấy 1 s làm mục tiêu. Luật chọn: đạt ≥ 75 % và các luật chống đổi nghĩa, rồi chọn cấu hình
   thêm ít độ trễ nhất; không dùng LLM nếu lớp không LLM đã đạt (Task 11 Step 4b). Thay mục 4 ở trên về phần độ trễ.
10. Cổng live 2 lượt cờ tắt + 2 lượt cờ bật (~0,11 USD), điều kiện "chạy thật Đợt 2" coi như đã đạt — đã duyệt.
11. Ứng viên rời đi giữa chừng: **HR quyết** (giữ `awaiting_hr`) — ngoài phạm vi plan này, ghi để không hỏi lại.

**11/11/2026 (sau review Task 5):**
12. Mục tiêu ≥ 75 % tính trên **thuật ngữ có trong từ vựng của buổi** (in-vocab). Số "mọi từ tiếng Anh" vẫn báo cáo bên cạnh. Lý do:
    trên nửa tune, 110/148 lượt là từ tiếng Anh thường (code, data…), không phải thuật ngữ JD/CV.
13. Đo lớp 1 **ngay** (~0,47 USD, Groq, 3 kiểu × 508 câu): phần đo của Task 9 (prompt.py, stt_call.py, run_stt.py, Step 5–6) làm
    trước Task 6; phần nối vào agent (`on_vocabulary` → `update_options`) làm sau Task 8. Lý do: số 03/11 cho thấy prompt cố định
    làm Groq v3 tệ đi (60,7 % → 46,9 %); biết sớm lớp 1 có dùng được không thì mới biết dồn sức vào lớp 3 hay không.
14. Kết quả đo lớp 1 (vòng `lop1`, 0,47 USD; từ vựng mô phỏng nên lạc quan): prompt tăng độ đúng nhưng WER +6–7 điểm do một nhóm nhỏ
    câu hỏng (mất đoạn, chép lại prompt, thêm chữ). Người dùng chọn **gọi 2 lần song song + chặn câu hỏng** (Task 9b): mỗi đoạn gửi
    Groq cùng lúc bản có prompt `natural` và bản không prompt; dùng bản có prompt trừ khi nó chép lại khung prompt hoặc số từ
    < 0,8 × (hay > 1,5 ×) bản không prompt, khi đó dùng bản không prompt. Đo thử offline (ngưỡng chọn trên nửa tune): nửa test in-vocab
    65,8 → 80,8 %, WER 40,4 → 41,0 %. Tiền STT gấp đôi; cờ vẫn tắt tới khi đo trên giọng người dùng (Task 11).

**Chỗ lệch thiết kế** (đã được duyệt ở mục 7, 8, 10):
- Thiết kế §3 đặt lớp sửa **trước** bộ lọc câu bịa; v2 lọc câu bịa trên chữ thô trước rồi mới sửa (Task 8). Lý do: bộ lọc khớp theo
  độ phủ cụm nên một thay thế có thể làm câu bịa lọt; và không tốn một lần gọi LLM cho mỗi đoạn tiếng động. Lớp sửa chỉ chèn thuật
  ngữ của từ vựng nên không biến câu thật thành câu bịa; bộ lọc cả lượt vẫn chạy trên chữ đã sửa.
- Danh sách từ tiếng Việt tải lúc build image; máy thiếu file thì lớp 2 chỉ gộp cụm Latin (Task 4).
- Cổng live: 2 lượt cờ tắt + 2 lượt cờ bật trên cùng HEAD, ngưỡng độ trễ như Task 12 Step 7.
