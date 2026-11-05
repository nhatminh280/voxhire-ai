# Benchmark STT: thêm 2 bộ test mới (FLEURS vi, vi-asr-tech-test) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (Sonnet viết code theo từng task, Opus review cuối cùng, theo prompt của người dùng). Steps dùng checkbox (`- [ ]`).

**Goal:** Chạy groq-turbo, groq-v3, fw-phowhisper-large, fw-whisper-v3 trên FLEURS vi (300 câu) và vi-asr-tech-test (508 câu), rồi sinh báo cáo `ket-qua-<ngày>-bo-moi.md` có mục "Chọn STT cho VoxHire" so sánh 4 model trên 3 bộ (cùng ViMedCSS đã có).

**Architecture:** Làm **thêm, không sửa chỗ cũ**: mỗi bộ mới có manifest riêng và thư mục kết quả riêng (`runs/bo-moi/<bộ>/`), nên `score_all`, `report.build`, `runs/scores.json`, `runs/prompts.json`, `manifest.jsonl` (các thứ mà 103 test hiện tại pin) không bị chạm. Mã mới nằm ở file mới (`score_sets.py`, `report_bo_moi.py`, `run_bo_moi.py`, notebook mới); chỗ cũ chỉ sửa thêm đúng 3 nơi nhỏ (xem File Structure). Tái dùng `score.score_run`, `score.cs_stats`, `score.paired_delta_ci`, `run_groq.make_record`.

**Tech Stack:** Python 3.12 (`.venv` của bộ công cụ), pytest, jiwer, pyarrow/huggingface_hub, ffmpeg, Groq API (urllib), Kaggle CLI (venv riêng ngoài repo).

**Spec:** `.superpowers/prompt-session-benchmark-stt.md` (yêu cầu của người dùng); kế hoạch gốc `ai-services/__document__/stt-benchmark/plan.md`; kết quả ViMedCSS `ket-qua-2026-11-03.md`.

## Global Constraints

- Nhánh `feat/ai-orchestrator`: KHÔNG đổi nhánh, KHÔNG push, KHÔNG merge. Trả lời người dùng bằng tiếng Việt, đơn giản.
- Chỉ sửa trong `ai-services/evaluation/stt/` và `ai-services/__document__/stt-benchmark/`. KHÔNG đụng `ai-services/__document__/dot-1-sua-loi/` và code dịch vụ. KHÔNG `git add -A`; commit bằng `git add <file>` rồi `git commit -- <file>...`.
- KHÔNG commit: `data/`, `runs/`, `manifest*.jsonl` (trừ `manifest.ids*.jsonl`), `prompts.json`, zip, transcript của bất kỳ dataset nào.
- 103 test hiện có phải xanh sau mỗi task (`cd ai-services/evaluation/stt && .venv/bin/python -m pytest tests -q`). Các file cũ trong `runs/` không đổi (kiểm bằng sha256 trước/sau, Task 7).
- Khoá Groq: chỉ đọc `STT_VI_API_KEY` qua `run_groq.read_env`; không source `.env`, không in khoá. Token Kaggle `~/.kaggle/access_token`: không in, không cat, không ghi đi đâu.
- Chi phí Groq: in ước tính tổng **trước** khi chạy, tổng ≤ 3 USD (`COST_CAP_USD`). Giá hiện có: turbo 0,04 USD/giờ, v3 0,111 USD/giờ, tối thiểu 10 s mỗi request.
- Mọi số trong báo cáo do code sinh ra; chỉ so sánh trong cùng một bộ và cùng lượt chạy; chữ viết tay trong báo cáo không chứa chữ số (theo quy ước test cũ `test_notes_still_have_no_digits`).
- Commit: `git -c user.name="<author-name>" -c user.email=<email> commit ...`. Dòng cuối message: xem câu hỏi 3 bên dưới. Không push.
- AGENTS.md yêu cầu `gitnexus_impact` / `gitnexus_detect_changes`, nhưng phiên này không có tool GitNexus; thay bằng `codegraph_impact` trước khi sửa `run_groq.prompt_kind`, `run_groq.main`, `prepare.main` và `git diff --stat` + chạy 103 test trước khi commit.
- License: FLEURS CC-BY-4.0; vi-asr-tech-test **CC BY-NC 4.0** (dùng cho đồ án được; the company dùng thương mại cần hỏi pháp lý). Dataset Kaggle phải để Private.

## Quyết định cần bạn chọn (mình đề xuất sẵn, cứ nói "ok" nếu đồng ý)

1. **FLEURS noisy/badmic: đề xuất KHÔNG làm.** Chịu nhiễu đã đo trên ViMedCSS; làm thêm tốn ~0,30 USD Groq (ước tính) + ~32 phút chạy Groq mỗi model (3,2 s/request × 600 request) + thêm code sinh nhiễu/`build_items` nhiều điều kiện + notebook phức tạp hơn. Nếu bạn muốn: làm sau, thành một task riêng.
2. **Cách tính "độ đúng từ tiếng Anh" (cho 2 bộ không có nhãn đoạn tiếng Anh): đề xuất "từ ASCII trong bản chuẩn, trừ âm tiết tiếng Việt không dấu".** Lý do: lấy mọi từ ASCII thì lẫn `ba`, `la`, `to`, `an`, `ai` (tiếng Việt thật, rất dễ nhận đúng) làm số đẹp giả. Cách làm: từ trong bản chuẩn đã chuẩn hoá (`normalize.normalize`) được tính nếu (a) chỉ gồm `a-z0-9`, (b) có ít nhất một chữ cái, (c) có chữ số hoặc `f j w z`, hoặc KHÔNG khớp mẫu âm tiết tiếng Việt không dấu (phụ âm đầu + nguyên âm + phụ âm cuối hợp lệ). Hạn chế (báo cáo ghi rõ): từ tiếng Anh trùng âm tiết Việt (`in`, `net`, `mac`, `pin`, `ai`) bị bỏ, nên số từ ít hơn thực tế. Báo cáo in số từ giữ/bỏ và 15 từ thường gặp nhất của mỗi nhóm để bạn tự kiểm. Độ đúng = 1 − (từ bị thay/xoá theo căn chỉnh) / (số từ), dùng `score.cs_stats` nên không tính nhầm vị trí. Cách tệ hơn nhưng đơn giản: lấy mọi từ ASCII (nói nếu bạn muốn).
3. **Dòng `Co-Authored-By` của commit:** prompt ghi "Claude Opus 5.5", phiên này chạy Sonnet 5.5. Mình làm theo prompt trừ khi bạn bảo đổi.
4. (Mình tự quyết, không cần bạn chọn) Văn bản chuẩn FLEURS dùng cột `raw_transcription` (rồi qua `normalize` như mọi bộ khác); chữ số giữ nguyên, nên Whisper viết "năm" thay vì "5" bị tính lỗi (đã nêu trong báo cáo cũ); tên báo cáo thêm hậu tố `-bo-moi` vì `ket-qua-2026-11-03.md` đã có, không ghi đè.

## Chi phí và thời gian (ước tính thô, số thật do `run_bo_moi.py --dry-run` in ra)

| Việc | Cách tính | Ước tính |
|---|---|---|
| Tech-test, mỗi lượt/model | 508 request, clip ngắn (~3,5 s) nên bị làm tròn lên 10 s: ≈ 5080 s tính tiền | turbo 0,056 USD, v3 0,157 USD |
| Tech-test: plain + IT, 2 model | 2 lượt × 2 model | ≈ 0,43 USD |
| FLEURS plain, 2 model (300 câu, ≈ 12 s/câu, **chưa đo**) | ≈ 3600 s | ≈ 0,15 USD |
| **Tổng Groq (chỉ clean)** | | **≈ 0,6 USD** (trần 3 USD) |
| Thời gian Groq | 2632 request × 3,2 s; chạy turbo và v3 song song | ≈ 1,2 đến 2,3 giờ |
| Kaggle T4 | 2 model × (FLEURS plain + tech plain + tech IT), miễn phí | chưa đo; ước 30 đến 60 phút + tải model |

## Review Focus (đầu vào dễ làm hỏng nhưng spec không nói; mỗi dòng có test ở task sở hữu)

1. `prepare.py --sets fleurs,techtest` chạy lại không được ghi đè `manifest.jsonl`, `manifest.ids.jsonl` (của ViMedCSS) hay chạy lại tải MUSAN/sinh nonspeech. → test ở Task 1.
2. `run_groq.py` cho bộ mới không được ghi đè `runs/prompts.json` (nó đang giữ prompt oracle của ViMedCSS). → test ở Task 3.
3. Câu không có từ ASCII nào (đa số câu FLEURS) không được chia 0/0; nếu cả bộ không có thì độ đúng là "không có" chứ không phải 0 hay 1. → test ở Task 2.
4. Một lượt thiếu câu / có bản ghi `error` phải bị gắn CHƯA ĐỦ và loại khỏi xếp hạng; một model chưa chạy bộ nào đó thì ô trống "chưa chạy", báo cáo không sập. → test ở Task 5.
5. Clip MP3 hỏng khi giải mã (tech-test) phải làm `prepare` dừng và nêu id, không âm thầm bỏ (sẽ làm 508 thành 507 mà báo cáo vẫn ghi 508). → test ở Task 1.

---

## File Structure

| File | Việc | Loại |
|---|---|---|
| `prepare.py` | thêm `load_fleurs`, `load_techtest`, nhánh "bộ chỉ clean" trong `main` | sửa (thêm) |
| `run_groq.py` | thêm chế độ `it` vào `prompt_kind`; `main` không ghi `prompts.json` khi manifest không có ViMedCSS | sửa (nhỏ) |
| `run_bo_moi.py` | bảng job, ước tính tổng chi phí, chạy `run_groq.py` từng job | mới |
| `score_sets.py` | `ascii_terms`, `score_set`, CLI → `runs/bo-moi/scores.json` | mới |
| `pack_kaggle.py` | thêm `build_bundle_sets` + cờ `--sets` (không đổi `build_bundle`) | sửa (thêm) |
| `kaggle_faster_whisper_bo_moi.ipynb` | notebook cho 2 bộ mới (tự chứa, như notebook cũ) | mới |
| `report_bo_moi.py` | báo cáo markdown + mục "Chọn STT" | mới |
| `.gitignore`, `README.md`, `KAGGLE.md` | thêm file mới/lệnh mới | sửa |
| `tests/test_bo_moi_*.py` | test mới (không dùng dữ liệu thật, trừ test pin đã có sẵn) | mới |

---

### Task 1: `prepare.py` — tải và dựng FLEURS vi + tech-test

**Files:** Modify `prepare.py` (thêm hàm, sửa `main`); Test `tests/test_bo_moi_prepare.py`; Modify `.gitignore` (thêm `manifest.fleurs.jsonl`, `manifest.techtest.jsonl`, `kaggle_bundle_bo_moi.zip`).

**Interfaces:**
- Produces: `FLEURS_REPO = "google/fleurs"`, `TECH_REPO = "g-group-ai-lab/vi-asr-tech-test"`, `N_FLEURS = 300`.
  `candidates_fleurs(rows: list[dict]) -> list[dict]` và `candidates_tech(rows: list[dict]) -> list[dict]` (thuần, có test): trả `{"source_id": str, "text": str, "duration_s": float}`, bỏ câu rỗng.
  `load_fleurs(n, seed, out_dir) -> list[dict]` và `load_techtest(n, seed, out_dir) -> list[dict]`: ghi `data/<bộ>/clean/<id>.wav` (qua `to_wav16k`), trả mẫu đã gắn `duration_s` đo từ wav.
- Manifest ra: `manifest.fleurs.jsonl`, `manifest.techtest.jsonl` (đầy đủ text, local) và `manifest.ids.fleurs.jsonl`, `manifest.ids.techtest.jsonl` (chỉ id, được commit). Hàng: `id` = `"<bộ>-<slug(source_id)>"`, `set`, `source_id`, `text`, `duration_s` (từ `build_rows` với `noise_ids=None`).

- [ ] **Step 1: Test hỏng trước.** `test_candidates_fleurs_uses_raw_transcription` (hàng `{"id": 7, "raw_transcription": "Đối với Springboks, trận này.", "transcription": "..."}` → `text` = bản raw, `source_id` = `"7"`); `test_candidates_drop_empty_text`; `test_select_sample_fixed_seed_300_of_857` (pool 857 giả → 300, cùng seed cho cùng id, đã sắp theo `source_id`); `test_main_clean_only_sets_do_not_touch_vimedcss_files` (monkeypatch `prepare.HERE` sang `tmp_path`, loaders giả, ghi sẵn `manifest.jsonl` + `manifest.ids.jsonl` giả; chạy `main(["--sets","fleurs,techtest"])` → hai file cũ nguyên byte, bốn file mới có mặt, `load_noise_pool` KHÔNG được gọi); `test_undecodable_mp3_stops_with_the_id` (`to_wav16k` giả ném `CalledProcessError` → `SystemExit`/exception nêu id clip, không trả mẫu thiếu).
- [ ] **Step 2:** `.venv/bin/python -m pytest tests/test_bo_moi_prepare.py -q` → FAIL (chưa có hàm).
- [ ] **Step 3: Cài đặt** như Interfaces. FLEURS đọc `parquet-data/vi_vn/test-00000-of-00001.parquet` (857 câu, 1 row group, ~0,7 GB, như cách `load_vimedcss` đọc parquet qua `HfFileSystem(token=False)`); tech-test đọc `data/test-00000-of-00001.parquet` (508 câu, ~10 MB), `n` = toàn bộ. `main`: `main(argv=None)`; nếu `--sets` chỉ gồm `fleurs`/`techtest` thì bỏ qua `load_noise_pool`, `make_degraded`, `make_nonspeech` và không ghi `manifest.jsonl`/`manifest.ids.jsonl`. Khi lỗi giải mã: `raise SystemExit(f"không giải mã được {id}")`. Trước khi sửa `main`: `codegraph_impact` cho `prepare.main`.
- [ ] **Step 4:** chạy test mới + toàn bộ 103 test → PASS.
- [ ] **Step 5: Commit** `prepare.py`, `.gitignore`, `tests/test_bo_moi_prepare.py`.

### Task 2: `score_sets.py` — từ ASCII và chấm điểm theo bộ

**Files:** Create `score_sets.py`; Test `tests/test_bo_moi_score.py`.

**Interfaces:**
- Consumes: `normalize.normalize`, `score.score_run(recs, refs, covered, term_sets, copy_prompt) -> dict`, `score.load_jsonl`, `run_groq.IT_PROMPT`.
- Produces:
  `is_vi_syllable(tok: str) -> bool` (âm tiết tiếng Việt không dấu hợp lệ: phụ âm đầu `ngh gh kh nh ng ph th tr ch gi qu b c d g h k l m n p q r s t v x` hoặc rỗng + nguyên âm ASCII `a e i o u y` (tổ hợp `ai ao au ay eo ia iu oa oe oi ua ui uy`) + vần cuối `c ch m n ng nh p t` hoặc rỗng).
  `ascii_terms(ref_text: str) -> list[str]`: các từ của `normalize(ref_text)` thoả quy tắc ở câu hỏi 2, giữ thứ tự và lặp.
  `load_refs_with_terms(manifest: Path) -> dict[str, dict]`: như `score.load_refs` nhưng mỗi hàng có thêm `en_spans = ascii_terms(text)` (chỉ trong bộ nhớ, không ghi lại manifest).
  `score_set(set_dir: Path, manifest: Path) -> dict`: đọc mọi `<config>-<mode>.jsonl` (mode ∈ `plain`, `it`) trong `set_dir`, trả `{"facts": {...}, "runs": {"<config>-<mode>": score_run(...)}}`; `facts` gồm `utts`, `minutes`, `ascii_tokens_kept`, `ascii_tokens_dropped`, `top_kept` (15), `top_dropped` (15), `digit_token_share` (tỉ lệ từ chuẩn có chữ số). Lượt mode `it` truyền `copy_prompt=IT_PROMPT`.
  CLI `python score_sets.py` → ghi `runs/bo-moi/scores.json` = `{"sets": {...}, "meta": {"fw": fw-meta.json nếu có}}`.

- [ ] **Step 1: Test hỏng trước.** `test_is_vi_syllable`: đúng cho `ba la to an em anh ai chi`; sai cho `docker deep learning snap grid web load file process search code app link email python sql`. `test_ascii_terms_keeps_digit_and_foreign_letters_drops_vi_and_pure_numbers`: `"mình load cái file process mp3 ba 2024 và 4k"` → `["load","file","process","mp3","4k"]`. `test_ascii_terms_none_for_pure_vietnamese`: `"văn hóa và bộ lạc cổ xưa"` → `[]`. `test_set_with_no_ascii_terms_gives_none_not_zero` (bộ 2 câu không có từ ASCII → `term_acc`/độ đúng là `None`, không ZeroDivision; `cs_wer` hiện chia `max(1, …)` nên test chốt cách `score_sets` trả `None` khi `terms == 0`). `test_score_set_reads_plain_and_it_runs_only` (file `scores.json`, `prompts.json` lạ trong `set_dir` bị bỏ qua). `test_old_score_all_unchanged` = chạy lại `tests/test_report_merge.py` (không cần viết mới).
- [ ] **Step 2:** chạy → FAIL.
- [ ] **Step 3: Cài đặt.** Độ đúng từ ASCII = `1 - cs_wer` của `score_run` (đã dựa căn chỉnh `cs_stats`), trả `None` khi số từ = 0; thêm trường này vào kết quả của `score_set`, không sửa `score.py`.
- [ ] **Step 4:** test mới + 103 test → PASS.
- [ ] **Step 5: Commit** `score_sets.py`, `tests/test_bo_moi_score.py`.

### Task 3: Groq runner cho bộ mới

**Files:** Modify `run_groq.py:167-174` (`prompt_kind`) và `main` (khối `prompts`); Create `run_bo_moi.py`; Test `tests/test_bo_moi_groq.py`.

**Interfaces:**
- Produces: `prompt_kind("it", <bộ bất kỳ>) == "it-fixed"` (mọi mode khác giữ nguyên giá trị cũ); `--mode` của `run_groq.py` nhận thêm `it`.
  `run_bo_moi.JOBS: list[tuple[str, str, str]]` = `(config, set, mode)`: với `config` ∈ {`groq-turbo`, `groq-v3`}: `(fleurs, plain)`, `(techtest, plain)`, `(techtest, it)`.
  `estimate_jobs(jobs, stt_dir) -> list[dict]` (mỗi dòng: job, số request, giây tính tiền, USD) và `total_usd(rows) -> float`; `main()` in bảng + tổng, thoát mã 1 nếu tổng > `run_groq.COST_CAP_USD`; `--dry-run` chỉ in; không có thì chạy từng job bằng `subprocess` (`run_groq.py --config … --mode … --manifest manifest.<bộ>.jsonl --data data --out runs/bo-moi/<bộ>`); `--config` giới hạn một model (để chạy turbo và v3 ở hai tiến trình song song).

- [ ] **Step 1: Test hỏng trước.** `test_prompt_kind_it_mode_for_any_set` + `test_prompt_kind_old_values_unchanged` (bảng 3 mode × `vimedcss`/`nonspeech`/`fleurs` bằng đúng giá trị hiện tại: plain→None; vocab/vocabnat với bộ khác vimedcss→`it-fixed`; vocab→`oracle`; vocabnat→`oracle-nat`). `test_estimate_total_uses_10s_minimum_and_prices` (manifest giả 3 clip 2 s, 4 s, 12 s: giây tính tiền = 10+10+12; turbo = 32/3600×0,04). `test_over_cap_aborts_before_any_request` (giả `COST_CAP_USD` nhỏ → mã 1, `subprocess.run` không được gọi). `test_run_groq_does_not_write_prompts_json_for_new_sets` (manifest chỉ có `fleurs`, `--dry-run` tắt, `transcribe` giả → `out/prompts.json` không tồn tại; `runs/prompts.json` thật không bị chạm).
- [ ] **Step 2:** chạy → FAIL.
- [ ] **Step 3: Cài đặt.** `prompt_kind`: thêm `if mode == "it": return "it-fixed"` trước các nhánh cũ. `main`: nếu không hàng nào có `set == "vimedcss"` thì `prompts = {"it_prompt": run_groq.IT_PROMPT}` và không ghi `prompts.json`, không gọi `require_vocabnat`; ngược lại giữ hành vi cũ nguyên văn. `choices` của `--mode` = `MODES + ("it",)` (không đổi `MODES`, vì `report.py` dùng nó). `pkey` thêm đường `it-fixed` đã có sẵn. Trước khi sửa: `codegraph_impact` cho `prompt_kind` và `main`, báo bán kính ảnh hưởng.
- [ ] **Step 4:** test mới + 103 test → PASS (đặc biệt `test_final_fixes`, `test_report_merge`).
- [ ] **Step 5: Commit** `run_groq.py`, `run_bo_moi.py`, `tests/test_bo_moi_groq.py`.

### Task 4: Gói Kaggle + notebook cho 2 bộ mới

**Files:** Modify `pack_kaggle.py` (thêm hàm, giữ `build_bundle`); Create `kaggle_faster_whisper_bo_moi.ipynb`; Test `tests/test_bo_moi_kaggle.py`.

**Interfaces:**
- Produces: `pack_kaggle.build_bundle_sets(stt_dir: Path, out: Path, sets: tuple[str, ...]) -> list[str]`: zip gồm `manifest.<bộ>.jsonl`, `prompts.json` (`{"it_prompt": IT_PROMPT}`), `data/<bộ>/clean/*.wav`; thiếu manifest/data thì `SystemExit` nói chạy `prepare.py`. CLI `python pack_kaggle.py --sets fleurs,techtest --out kaggle_bundle_bo_moi.zip`.
  Notebook: ô helper có marker `# === HELPERS (tested) ===` (cùng cách test cũ exec ô này); `JOBS = (("fleurs", ("plain",)), ("techtest", ("plain", "it")))`; kết quả ghi `/kaggle/working/runs/<bộ>/<config>-<mode>.jsonl` cùng khoá với `run_groq.make_record`; `fw-meta.json` như notebook cũ (ghi revision model, `beam_size=5`, `temperature=0`, `language="vi"`, `vad_filter=False`, tắt ngưỡng tự lọc).

- [ ] **Step 1: Test hỏng trước.** `test_bundle_sets_contains_only_requested_sets_and_it_prompt` (không có `vimedcss`, không có `_noise`); `test_old_build_bundle_unchanged` (test cũ `test_pack_kaggle.py` vẫn xanh); `test_notebook_helpers_match_run_groq` (exec ô helper: `build_items` cho `fleurs`/`techtest` ra cùng `id`, `set`, `cond`, `prompt_kind` như `run_groq.build_items(..., mode, None)` cho cả `plain` và `it`; khoá của `make_record` bằng khoá của `run_groq.make_record`); `test_notebook_has_no_outputs_and_compiles_and_pins_revision`.
- [ ] **Step 2:** chạy → FAIL.
- [ ] **Step 3: Cài đặt.** Notebook là bản sao có chỉnh của notebook cũ (notebook cũ tự chứa, không import repo; giữ nguyên tính chất đó). `KAGGLE.md`: thêm mục ngắn cho 2 bộ mới bằng tiếng Việt.
- [ ] **Step 4:** test mới + 103 test → PASS.
- [ ] **Step 5: Commit** `pack_kaggle.py`, `kaggle_faster_whisper_bo_moi.ipynb`, `KAGGLE.md`, `tests/test_bo_moi_kaggle.py`.

### Task 5: `report_bo_moi.py` — báo cáo và mục "Chọn STT"

**Files:** Create `report_bo_moi.py`; Test `tests/test_bo_moi_report.py`.

**Interfaces:**
- Consumes: `runs/bo-moi/scores.json` (Task 2) và `runs/scores.json` (đọc ViMedCSS clean `plain`, nonspeech; chỉ đọc, không ghi); `report.CONFIG_ORDER`, `report.fmt/pct/table/label/host_of`, `run_groq.CONFIGS` (giá).
- Produces: `build(new_scores: dict, old_scores: dict | None, date: str) -> tuple[str, list[str]]` (markdown, cảnh báo); CLI `python report_bo_moi.py --date YYYY-MM-DD` → `../__document__/stt-benchmark/ket-qua-<date>-bo-moi.md`, từ chối ghi đè file đã có trừ khi có `--force`.
- Nội dung (số do code sinh): (1) dữ liệu từng bộ: nguồn, license, số câu, số phút, seed; (2) bảng theo bộ: mỗi run một hàng với WER thô và khoảng tin 95%, WER sau lọc, CER, độ đúng từ ASCII (kèm số từ), tỉ lệ rỗng, tỉ lệ lọc nhầm, latency p50/p95 (ghi rõ nơi chạy), USD/giờ; (3) so sánh ghép cặp trong cùng bộ (A−B, `plain`; và `it` − `plain` trên tech-test, có CI); (4) cách tính từ ASCII + số từ giữ/bỏ + 15 từ mỗi nhóm; (5) cảnh báo; (6) **"Chọn STT cho VoxHire"**: bảng 4 model × 3 bộ (ViMedCSS clean, FLEURS, tech-test plain và IT), thứ hạng trong từng bộ, đánh dấu chênh lệch "rõ"/"chưa rõ" theo CI ghép cặp, kèm tỉ lệ ảo giác trên clip không lời và chi phí/giờ (ViMedCSS đã có), và các lựa chọn kèm đánh đổi (Groq API vs tự chạy GPU); báo cáo **không** tự chốt, quyết định là của người dùng.
- Cảnh báo bắt buộc (chữ viết tay, không chữ số; số đi kèm do code in): cỡ mẫu nhỏ và khoảng tin rộng; FLEURS có thể đã nằm trong dữ liệu huấn luyện/đánh giá của Whisper hoặc PhoWhisper (chưa kiểm chứng được) nên số FLEURS có thể lạc quan; transcript tech-test chưa kiểm chứng (kèm số câu mà cả 4 model đều WER > 50% làm dấu hiệu nhãn sai) ; license BY-NC của tech-test và chuyện the company dùng thương mại; chữ số vs số đọc thành chữ (kèm `digit_token_share`); chỉ clean, không đo nhiễu ở 2 bộ mới; quy tắc từ ASCII là heuristic; latency chỉ so trong cùng nơi chạy.

- [ ] **Step 1: Test hỏng trước** (scores tổng hợp nhỏ trong `tmp_path`, theo kiểu `tests/test_report_merge.py`): `test_report_has_a_table_per_set_and_a_selection_section`; `test_selection_ranks_within_each_set_only` (đổi giá trị một bộ không làm đổi thứ hạng bộ khác); `test_incomplete_or_errored_run_is_flagged_and_not_ranked`; `test_missing_model_shows_not_run_without_crashing` (thiếu `fw-whisper-v3` ở tech-test); `test_all_required_warnings_present` (kiểm từ khoá: FLEURS, huấn luyện, tech-test, BY-NC, cỡ mẫu, chữ số, chỉ clean); `test_hand_text_has_no_digits` (cắt các hàng bảng, kiểm văn bản còn lại không có chữ số, theo mẫu `test_notes_still_have_no_digits`); `test_refuses_to_overwrite_existing_report`; `test_old_scores_none_still_builds` (không có `runs/scores.json` thì mục ViMedCSS ghi "không có dữ liệu").
- [ ] **Step 2:** chạy → FAIL.
- [ ] **Step 3: Cài đặt** (một hàm cho mỗi phần; không sửa `report.py`).
- [ ] **Step 4:** test mới + 103 test → PASS.
- [ ] **Step 5: Commit** `report_bo_moi.py`, `tests/test_bo_moi_report.py`.

### Task 6: README

**Files:** Modify `README.md` (mục nguồn dữ liệu, lệnh mới, license BY-NC, chuyện `build_prompts`/`prompts.json` vẫn của ViMedCSS và bộ mới dùng thư mục `runs/bo-moi/`). Test: `tests/test_bo_moi_docs.py::test_readme_states_by_nc_and_new_commands` (các từ khoá `CC BY-NC`, `run_bo_moi.py`, `score_sets.py`, `report_bo_moi.py`).
- [ ] Viết, chạy test, commit `README.md` + test.

### Task 7: Chạy thật (không phải code; mỗi bước báo kết quả cho bạn)

- [ ] **Step 1: Mốc chống ghi đè.** `sha256sum runs/*.jsonl runs/scores.json runs/prompts.json manifest.jsonl manifest.ids.jsonl > <scratchpad>/truoc.sha`.
- [ ] **Step 2: Dữ liệu.** `.venv/bin/python prepare.py --sets fleurs,techtest` (~0,7 GB tải FLEURS). In cho bạn: số câu, số phút, 10 câu mẫu của mỗi bộ (đầu ra đã cắt ngắn, không dán cả transcript lên chỗ khác).
- [ ] **Step 3: Ước tính.** `.venv/bin/python run_bo_moi.py --dry-run` → bảng 6 job + tổng; dừng nếu > 3 USD.
- [ ] **Step 4: Groq.** Thử `--limit 3` trước (vài xu), rồi chạy đủ hai tiến trình nền (`--config groq-turbo`, `--config groq-v3`); theo dõi log; chạy tiếp được nếu 429/ngắt.
- [ ] **Step 5: Kaggle** (song song với Step 4). Tạo venv ngoài repo (scratchpad): `python3 -m venv <dir> && <dir>/bin/pip install kaggle six`; `pack_kaggle.py --sets fleurs,techtest --out kaggle_bundle_bo_moi.zip`; thư mục dataset trong scratchpad với `dataset-metadata.json` (id `<user>2004/voxhire-stt-bench-vi-bo-moi`, **private**), `kaggle datasets create -p <dir>`; thư mục kernel với `kernel-metadata.json` (`enable_gpu` và `enable_internet` true, `dataset_sources`, private), `kaggle kernels push -p <dir> --accelerator NvidiaTeslaT4`; `kaggle kernels status`; `kaggle kernels output` về scratchpad rồi chép vào `runs/bo-moi/<bộ>/` (không ghi đè file cũ), `fw-meta.json` → `runs/bo-moi/fw-meta.json`. Dataset/notebook cũ không đụng. Không in token.
- [ ] **Step 6: Chấm và báo cáo.** `score_sets.py`; `report_bo_moi.py --date <ngày chạy>`; đọc báo cáo, kiểm các cảnh báo và mục chọn STT.
- [ ] **Step 7: Kiểm.** `sha256sum -c truoc.sha` (phải khớp hết); 103 test cũ + test mới xanh; `git status` chỉ có file của mình (và `dot-1-sua-loi/` vẫn untracked như lúc đầu).
- [ ] **Step 8: Opus review** toàn bộ diff của nhánh (subagent Opus, nhận diff chứ không nhận kết luận của mình); sửa lỗi nếu có; commit báo cáo `.md` mới (báo cáo chứa số đo và trích ngắn, không chứa transcript, nên commit được; mình sẽ kiểm trước khi `git add`).

---

## Self-review

- **Phủ yêu cầu:** FLEURS 300 câu seed cố định clean (T1,T7); tech-test 508 clean + license BY-NC (T1,T5,T6); groq plain + IT prompt, Kaggle cùng chế độ (T3,T4,T7); in ước tính, ≤ 3 USD (T3); hỗ trợ nhiều bộ không đổi số cũ (kiến trúc + T3 `test_prompt_kind_old_values_unchanged` + 103 test + sha256); từ ASCII ghi rõ cách tính (T2,T5); báo cáo sinh bằng code + bảng theo bộ + cảnh báo + mục chọn STT (T5); ràng buộc commit/branch/secret (Global Constraints, T7).
- **Chỗ lệch so với gợi ý trong prompt (nói rõ):** không "sửa" `build_prompts`/`score_all`/`build_items` cho đa bộ mà **thêm đường song song** (manifest + thư mục + module riêng). Lý do: các test pin đọc thẳng `runs/scores.json` và `runs/*.jsonl` thật; chạm chúng có rủi ro làm đổi số hàng cũ. `build_items` đã chạy đúng cho bộ clean-only nên không cần sửa; sẽ cần sửa nếu bạn chọn làm noisy/badmic cho FLEURS (câu hỏi 1).
- **Kiểu/tên nhất quán:** `ascii_terms`, `score_set`, `JOBS`, `estimate_jobs`, `build_bundle_sets`, `build` dùng nhất quán giữa các task; mode mới tên `it`; thư mục `runs/bo-moi/<bộ>/`.
