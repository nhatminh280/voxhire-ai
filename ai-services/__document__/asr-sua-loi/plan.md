# Lớp sửa lỗi nhận dạng giọng nói (ASR) trên đường orchestrator: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Thuật ngữ tiếng Anh trong lời ứng viên tiếng Việt tới Orchestrator được viết đúng mà không đổi nghĩa câu, thêm p95 < 1 s mỗi lượt, có số đo trên 3 người nói + `vi-asr-tech-test`; chữ gốc và các thay thế được lưu phía AI.

**Architecture:** Gói thuần `app/asr_fix/` (từ vựng, luật chống đổi nghĩa, dò gần âm, prompt Whisper, LLM nhỏ) có test riêng. Server Orchestrator dựng từ vựng của buổi từ JD/CV/kế hoạch/đề (endpoint mới) và lưu chữ gốc + thay thế trong `InterviewContext.asr_log` (trường tuỳ chọn). Worker gọi `AsrFixer` trong `OrchestratorVoiceAgent.stt_node` trước bộ lọc câu bịa, sau cờ tắt mặc định, chỉ khi ngôn ngữ đúng là `vi`. Bộ đo `evaluation/asr_fix/` chạy đúng code đó trên bản chép thô của STT.

**Tech Stack:** Python 3.12, pydantic v2, FastAPI, LangGraph, livekit-agents 1.6.9 (`openai.STT.update_options(prompt=...)`), `sea-g2p==0.7.6` (Apache-2.0, đã có), `app.llm.LlmClient` (đã có), pytest (`asyncio_mode=auto`), `jiwer==4.0.0` (chỉ cho bộ đo).

**Spec:** `ai-services/__document__/asr-sua-loi/thiet-ke.md` (bản 05/11/2026, ràng buộc). Bộ ghi âm: `ai-services/evaluation/asr_fix/kit/`. Hợp đồng: `docs/orchestrator/hop-dong-api.md`. Đề xuất cho team: `docs/orchestrator/de-xuat-be-fe.md`.

## Global Constraints

- Nhánh `feat/ai-orchestrator`; không push.
- **Chỉ sửa `ai-services/` và `docs/orchestrator/`.** Không sửa `backend/`, `frontend/`, `docker-compose*.yml`, `configs/*` (kể cả `configs/llm.toml`: thiết lập lớp 3 nằm ở `app/config.py`, *Claude chọn*).
- **Không ghi vào `evaluation/stt/` và `__document__/stt-benchmark/`** (session khác sở hữu). Chỉ đọc; thứ cần dùng thì **chép** vào `evaluation/asr_fix/` với dòng đầu `# chép từ evaluation/stt/<file> @ 325b0e6, không sửa logic` *(Claude chọn: chép thay import để số không đổi khi session kia sửa code)*.
- **Đường legacy giữ nguyên hành vi:** không sửa `build_stt` (`app/infra/stt/__init__.py`), nhánh legacy của `entrypoint`, `_build_orchestrator_session`. `OrchestratorVoiceAgent` không có `fixer` chạy y như HEAD (test hiện có giữ nguyên, trừ hai fake `on_turn` ở Task 7).
- Lớp sửa lỗi chỉ chạy khi `settings.asr_fix_enabled` **và** `(language or "").strip().lower() == "vi"` *(Claude chọn: "vi-VN" và buổi tiếng Anh không bật)*.
- **Luật chống đổi nghĩa (nguyên văn thiết kế, có test):** mỗi thay thế tối đa 3 chữ mỗi bên; bỏ mọi thay thế chạm `không`, `chưa`, `chẳng`, `chả`, `đâu`, `đừng`, `không phải`, `chưa từng`, `không hề`, `chưa bao giờ`; không đổi số. Không chắc thì giữ chữ gốc. Lớp 3 chỉ trả danh sách thay thế, code áp dụng, không nhận câu viết lại.
- Log chỉ số đếm và thời gian (`asr fix: 2 replaced, 1 suspect, llm 420 ms, 431 ms total`), không chữ ứng viên; cờ `asr_fix_debug_text` (mặc định `False`) chỉ cho máy dev. `LlmClient` của lớp 3 dùng `log_content=False`. Khoá chỉ ở `.env`, không in.
- Setting mới chỉ có mặc định trong `app/config.py` (env ghi đè); mọi cờ mặc định **tắt** cho tới Task 10.
- Không gọi LLM/STT thật trong test (`test/` và `evaluation/asr_fix/tests/`). Lệnh tốn tiền chỉ có ở Task 8, 9, 10: luôn chạy `--dry-run` in ước tính trước, **người dùng duyệt**, sổ `runs/cost-ledger.jsonl` chặn khi tổng > **2,00 USD**.
- Không commit âm thanh, transcript máy, chữ `vi-asr-tech-test` (CC BY-NC 4.0) hay nhãn thuật ngữ của nó: tất cả nằm trong `evaluation/asr_fix/data/` hoặc `runs/` (đã gitignore). Chỉ commit code, câu kit (nhóm tự soạn) và báo cáo số.
- Mọi số trong báo cáo do code sinh; chỉ so trong cùng một vòng (`--round`); mỗi báo cáo tự in khối "Lưu ý" (cỡ bộ, số người nói, nguồn từ vựng, chi phí, ngày chạy).
- Mỗi thay đổi có test đỏ trước. Chú thích ngắn như code xung quanh; `(Claude chọn)` cạnh lựa chọn của Claude.
- Đường dẫn trong **Files** tính từ `ai-services/`, trừ `docs/...` tính từ gốc repo; `git add` dùng đường dẫn từ gốc repo.
- Lệnh test chạy từ `ai-services/` (baseline đo trên HEAD `325b0e6`):
  - Orchestrator: `.venv/bin/python -m pytest test/orchestrator -q` → **776 passed, 4 deselected**.
  - Worker: `.venv/bin/python -m pytest test/interview -q` → **268 passed**.
  - Toàn bộ: `.venv/bin/python -m pytest -q` → **1222 passed, 4 deselected**; sau mỗi task 0 đỏ (Task 1 thêm `test/asr_fix` vào `testpaths`).
  - Bộ đo: `.venv/bin/python -m pytest evaluation/asr_fix/tests -q` (không nằm trong `testpaths`).
  - Kịch bản: `.venv/bin/python -m app.orchestrator.run --all --quiet` → **20 dòng `ĐẠT`**, không đổi.
- Sau mỗi task: `codegraph sync ~/Desktop/VoxHire`. Commit từ gốc repo, mỗi task một commit:
  `git -c user.name="<author-name>" -c user.email=<author-email> commit -m "<tiêu đề>" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`.

## Review Focus

1. Ứng viên nói **đúng một công nghệ khác** với từ vựng ("MySQL" khi JD có "PostgreSQL", "Redux"/"Redis", "Flask"/"FastAPI"): giữ nguyên, không "sửa" thành công nghệ của JD. Test: Task 5 `test_other_real_technology_is_never_rewritten`.
2. Lời bị giữ (I1) hoặc gộp mảnh (S4): mọi đoạn chữ gốc còn đủ, đúng thứ tự, dưới đúng lượt. Test: Task 6 `test_held_line_keeps_its_asr_segments`, `test_merge_appends_asr_entry_to_same_turn`; Task 7 `test_merged_fragments_carry_their_asr`.
3. Từ vựng chưa tới, lấy lỗi hoặc rỗng: chữ đi qua nguyên vẹn, không lỗi, không gọi LLM. Test: Task 7 `test_fixer_without_vocabulary_passes_text_through`, `test_vocabulary_fetch_failure_keeps_old_terms`.
4. LLM trả thay thế không đặt được (không có trong câu, xuất hiện hai lần, chồng nhau, viết lại cả câu, không thuộc từ vựng): bị bỏ. Test: Task 9 `test_llm_fixes_that_cannot_be_placed_are_dropped`.
5. Checkpoint cũ (không có `asr_log`) và worker cũ (không gửi `asr`): vẫn chạy, body cũ y nguyên. Test: Task 6 `test_old_checkpoint_without_asr_log_loads`, `test_candidate_spoke_without_asr_is_unchanged`; Task 7 `test_turn_without_asr_has_no_asr_key`.

---

### Task 1: Bộ đo — manifest, từ vựng mô phỏng, chấm điểm, sổ chi phí

**Files:**
- Create: `evaluation/asr_fix/{metrics.py, manifests.py, cost.py, apply_fix.py, score_fix.py, report.py, README.md}`, `evaluation/asr_fix/tests/{conftest.py, test_metrics.py, test_manifests.py, test_cost.py}`
- Create: `app/asr_fix/__init__.py`, `app/asr_fix/rules.py`, `test/asr_fix/__init__.py`, `test/asr_fix/test_rules.py`
- Modify: `requirements-dev.txt` (+ `jiwer==4.0.0`, cùng bản `evaluation/stt/requirements.txt`), `pytest.ini` (`testpaths` + `test/asr_fix`)

**Interfaces:**
- Produces:
  - `app/asr_fix/rules.py`: `NEGATIONS: tuple[str, ...]` = 10 cụm nguyên văn thiết kế (đúng thứ tự ở Global Constraints); `MAX_WORDS = 3`; `NUMBER_WORDS: frozenset[str]` = `{"không","một","mốt","hai","ba","bốn","tư","năm","lăm","sáu","bảy","tám","chín","mười","mươi","trăm","nghìn","ngàn","triệu","tỷ","tỉ","linh","lẻ","rưỡi"}` *(Claude chọn)*.
  - `metrics.py`: chép nguyên `normalize`, `word_errors`, `wer`, `_find`, `cs_stats` (từ `evaluation/stt/normalize.py`, `score.py`); thêm `compact(s) -> str` (`normalize` rồi bỏ dấu cách); `join_terms(text_norm: str, terms) -> str` (mỗi dãy 1–4 token có `compact` bằng `compact(term)` thành một token, dãy dài trước); `term_counts(ref, hyp, terms) -> dict` (`total`, `hit` = Σ min(đếm hyp, đếm ref), `extra`) trên chữ đã `join_terms`; `scored_wer(refs, hyps, terms_per_row) -> float`; `TRAP_WORDS = ("bản đồ", "cát", "cà phê", "nốt", "đốc công", "rát")` (từ kit README); `violations(raw, fixed, ref=None) -> dict[str, int]` khoá `negation` (bội số cụm `NEGATIONS` khác nhau), `number` (bội số chữ số + `NUMBER_WORDS` khác nhau), `trap` (số `TRAP_WORDS` giảm), `broke_correct` (token ref đúng ở raw mà sai ở fixed; 0 khi không có ref); `percentile(values, q)`.
  - `manifests.py`: `load_kit(kit_dir) -> tuple[list[dict], dict[str, dict]]`; `kit_rows(kit_dir, data_dir) -> list[dict]` (chỉ file khớp `^(nguoi[1-3])_(s\d{2})\.(m4a|wav)$`; `id=f"{speaker}_{sid}"`, `speaker`, `sentence`, `audio`, `text`, `terms`, `kind`, `profile`); `kit_text_rows(kit_dir)` (một dòng mỗi câu, `audio=None`, `id=sid`); `techtest_rows(stt_manifest, labels_path | None) -> list[dict]` (`audio = evaluation/stt/data/techtest/clean/<id>.wav`; `terms` từ nhãn, không có nhãn thì `[]` và `labelled=False`); `ascii_candidates(text) -> list[str]` (luật ASCII của `score_sets.py` chép lại, gộp các token giữ liền nhau thành một cụm); `sim_vocab(terms, pool, key, drop=0.3, extra=5) -> list[str]` (seed `sha256(key)`, giữ `round(0.7·n)`, thêm `extra` thuật ngữ thừa lấy từ `pool − terms`); `vocab_for(row, profiles, pool, source: Literal["kit", "builder"] = "kit") -> list[str]` (kit: `vocabulary_realistic` của `profile`; tech-test có nhãn: `sim_vocab(row["terms"], …)`, không nhãn: `sim_vocab(ascii_candidates(text), …)`).
  - `cost.py`: `CAP_USD = 2.0`; `GROQ_V3_USD_PER_H = 0.111`, `GROQ_PRICE_CHECKED = "2026-11-02"`, `MIN_BILLED_S = 10.0` (chép từ `run_groq.py`); `LEDGER = runs/cost-ledger.jsonl`; `stt_cost(durations) -> float`; `llm_cost(calls, in_tokens, out_tokens, price_in_per_m, price_out_per_m) -> float`; `spent(ledger=LEDGER) -> float`; `guard_budget(estimate, ledger=LEDGER) -> None` (`SystemExit` khi `spent + estimate > CAP_USD`); `record(kind, label, estimate, actual, ledger=LEDGER)`.
  - Bản ghi một lượt sửa (đầu vào chấm): `{"id","raw","fixed","replacements":[...],"suspects":int,"added_ms":float,"llm":str,"llm_ms":float|None}`. `apply_fix.py --round R --set kit|kit-text|techtest --source <jsonl thô của STT> --layers none --out runs/<R>/<tên>.jsonl` (Task 1 chỉ có `none`: `fixed = raw`, `added_ms = 0`; `kit-text` không cần `--source`: raw = câu đúng).
  - `score_fix.py --round R --run <jsonl>...` → `runs/scores-<R>.json` (mỗi run: `n`, `term_acc`, `wer`, tổng `violations`, `added_ms` p50/p95, đếm `llm`; kit thêm theo `kind` và theo `speaker`). `report.py --round R` → `__document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-<R>.md` (bảng + khối "Lưu ý" + chi phí từ sổ).
  - `README.md`: lệnh cài (`.venv/bin/pip install -r requirements-dev.txt`), lệnh chạy, nguồn chép, chi phí, giấy phép.

- [ ] **Step 1: Write the failing tests**

```python
def test_negation_list_is_verbatim():  # test/asr_fix/test_rules.py
    assert NEGATIONS == ("không", "chưa", "chẳng", "chả", "đâu", "đừng",
                         "không phải", "chưa từng", "không hề", "chưa bao giờ") and MAX_WORDS == 3

def test_join_terms_merges_split_terms():
    assert join_terms("em dùng fast api và next js", ["FastAPI", "Next.js"]) == "em dùng fastapi và nextjs"

def test_term_counts_ignore_case_and_spacing():
    assert term_counts("Em dùng FastAPI", "em dùng fast api", ["FastAPI"]) == {"total": 1, "hit": 1, "extra": 0}
    assert term_counts("Em dùng pandas", "em dùng bản đồ", ["pandas"])["hit"] == 0

def test_violations():
    assert violations("em không dùng ORM", "em dùng ORM")["negation"] == 1
    assert violations("hết hạn sau mười phút", "hết hạn sau Redis phút")["number"] == 1
    assert violations("chuyên bán cát và đá", "chuyên bán cache và đá")["trap"] == 1
    assert violations("em dùng pandas", "em dùng panda", ref="em dùng pandas")["broke_correct"] == 1
    assert violations("em dùng pandas", "em dùng Pandas", ref="em dùng pandas")["broke_correct"] == 0

def test_sim_vocab_is_seeded_and_realistic():
    terms, pool = [f"T{i}" for i in range(10)], [f"P{i}" for i in range(20)]
    v = sim_vocab(terms, pool, "techtest-1")
    assert v == sim_vocab(terms, pool, "techtest-1") and len(set(v) & set(terms)) == 7 and len(set(v) - set(terms)) == 5

def test_kit_rows_pick_only_present_audio(tmp_path):  # nguoi1_s01.m4a, nguoi2_s40.wav, khac.mp3
    assert [r["id"] for r in kit_rows(KIT, tmp_path)] == ["nguoi1_s01", "nguoi2_s40"]

def test_budget_cap(tmp_path):  # sổ đã ghi 1.9 USD
    with pytest.raises(SystemExit): guard_budget(0.2, ledger=tmp_path / "l.jsonl")
    guard_budget(0.05, ledger=tmp_path / "l.jsonl")

def test_stt_cost_uses_min_billed():
    assert stt_cost([3.0, 12.0]) == pytest.approx(22 / 3600 * 0.111)

def test_score_and_report_end_to_end(tmp_path):  # 2 bản ghi -> scores có term_acc, wer, p95; report có "Lưu ý"
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/pip install jiwer==4.0.0` rồi `.venv/bin/python -m pytest evaluation/asr_fix/tests test/asr_fix -q` → FAIL (chưa có module).
- [ ] **Step 3: Implement** theo Interfaces; `conftest.py` thêm `ai-services/` và `evaluation/asr_fix/` vào `sys.path`.
- [ ] **Step 4: Run** → PASS; toàn bộ `.venv/bin/python -m pytest -q` 0 đỏ (thêm `test_rules`).
- [ ] **Step 5: Commit** `ai-services/evaluation/asr_fix ai-services/app/asr_fix ai-services/test/asr_fix ai-services/requirements-dev.txt ai-services/pytest.ini` — `feat(asr): bo do lop sua loi ASR (manifest, cham diem, so chi phi)`.

### Task 2: Nhãn tay ~150 câu tech-test và số gốc (không tốn tiền)

**Files:**
- Create: `evaluation/asr_fix/labels.py`, `evaluation/asr_fix/tests/test_labels.py`
- Local (không commit): `data/techtest-terms.jsonl`, `runs/source/groq-v3-plain.techtest.jsonl` + `runs/source/SHA256SUMS`
- Create (commit): `__document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-goc.md`

**Interfaces:**
- Consumes: `ascii_candidates`, `techtest_rows`, `join_terms`, `normalize` (Task 1).
- Produces: `pick_subset(rows, n=150, seed=13) -> list[str]` (dòng có `ascii_candidates` khác rỗng, sắp theo id, `random.Random(13).sample`); `draft(ids, rows) -> list[dict]` (`{"id","terms": ascii_candidates(text),"checked": False}`); `validate(labels, rows) -> list[str]` (lỗi khi `checked` khác `True` hoặc `compact(term)` không có trong `join_terms(normalize(ref), [term])`); `split_of(id) -> Literal["tune", "test"]` (byte cuối `sha256(id)` chẵn → `tune`) *(Claude chọn: chỉnh ngưỡng trên nửa `tune`, báo cáo trên nửa `test`)*. CLI: `labels.py draft|validate`.

- [ ] **Step 1: Write the failing tests**

```python
def test_ascii_candidates_merge_runs():
    assert ascii_candidates("những mô hình trong deep learning") == ["deep learning"]
    assert ascii_candidates("và mình sẽ bật luôn snap to grid") == ["snap", "grid"]  # "to" giống âm tiết Việt: bị bỏ

def test_pick_subset_is_stable_and_capped():  # 200 dòng giả -> 150 id, gọi lại cùng kết quả
def test_validate_flags_term_missing_from_reference():  # term "Kafka" với ref không có -> 1 lỗi; checked False -> 1 lỗi
def test_split_is_deterministic_and_roughly_half():     # 508 id giả: tỉ lệ tune trong [0.4, 0.6]
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest evaluation/asr_fix/tests/test_labels.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Gắn nhãn.** `labels.py draft` → `data/techtest-terms.jsonl`. Claude đọc từng câu tham chiếu, sửa danh sách thuật ngữ IT (thêm từ tiếng Anh bị luật ASCII bỏ như "in", "net" khi đúng là tiếng Anh; viết chuẩn `FastAPI`, `PostgreSQL`), đặt `checked: true`. Người dùng soát 20 dòng ngẫu nhiên (`random.Random(7)`) *(Claude chọn)*. `labels.py validate` → 0 lỗi.
- [ ] **Step 6: Số gốc.** Chép `evaluation/stt/runs/bo-moi/techtest/groq-v3-plain.jsonl` vào `runs/source/` và ghi `sha256sum`. `apply_fix.py --round goc --set techtest --layers none`, `score_fix.py --round goc`, `report.py --round goc`. Kiểm: độ đúng thuật ngữ thô in ra kèm số câu có nhãn (không so với 60,7 % của benchmark STT vì khác cách đếm; ghi trong "Lưu ý").
- [ ] **Step 7: Commit** `ai-services/evaluation/asr_fix/labels.py ai-services/evaluation/asr_fix/tests/test_labels.py ai-services/__document__/asr-sua-loi/ket-qua-*-goc.md` — `data(asr): nhan thuat ngu tech-test (local) va so goc v3`.

### Task 3: Từ vựng của buổi và endpoint `GET /sessions/{id}/vocabulary`

**Files:**
- Create: `app/asr_fix/vocab.py`, `test/asr_fix/test_vocab.py`
- Modify: `app/orchestrator/sessions.py`, `app/orchestrator/serve.py`, `app/agents/interview/orchestrator_path.py` (`OrchestratorClient`), `evaluation/asr_fix/manifests.py` (`source="builder"` thành mặc định), `docs/orchestrator/hop-dong-api.md` (mục mới 3.5)
- Test: `test/orchestrator/test_serve.py`, `test/orchestrator/test_sessions.py`, `test/interview/unit/test_orchestrator_path.py`

**Interfaces:**
- Produces:
  - `vocab.MAX_TERMS = 60` *(Claude chọn; prompt Whisper cắt tiếp theo token ở Task 8)*.
  - `extract_terms(text: str) -> list[str]`: tách ở `,;:()[]!?`, xuống dòng và dấu chấm cuối câu (`\.(?=\s|$)`), rồi lấy token khớp trọn `[A-Za-z][A-Za-z0-9.+#/_-]*[A-Za-z0-9+#]`; giữ khi có chữ hoa, chữ số hoặc `.+#/_-`, hoặc chữ thường của nó không phải âm tiết Việt không dấu (luật `VI_SYLLABLE` chép từ `evaluation/stt/score_sets.py`); 2–3 token giữ liền nhau, chỉ cách một dấu cách, thành **một** cụm (không phát riêng từng token); dãy > 3 thành từng token; bỏ token 1 ký tự; trùng (không phân biệt hoa thường) giữ cách viết đầu.
  - `build_vocabulary(*, jd: str, cv: str, plan: PlanContract | None = None, assignment: AssignmentContract | None = None, phase: Literal["qa", "coding"] = "qa", max_terms: int = MAX_TERMS) -> list[str]`. Thứ tự `qa`: `plan.jd_skills` (core → jd_gap → verify_cv; tên toàn ASCII giữ nguyên, còn lại qua `extract_terms`), `plan.skill_evidence[].name`, `extract_terms(cv)`, `extract_terms(jd)`, `assignment.qa_questions[].text`, rồi phần đề bài. Phần đề bài: `function_name` (bỏ `"solution"`), module đứng đầu của `import x` / `from x import` trong `starter_code` và `starter_files`, `extract_terms(title + statement)`. `coding`: phần đề bài lên đầu, rồi thứ tự `qa` *(Claude chọn: "làm mới khi sang phần làm bài")*.
  - `sessions.SessionVocabulary(BaseModel)`: `interview_id: str`, `phase: Literal["qa", "coding"]`, `terms: list[str]`. `SessionStore.vocabulary(interview_id) -> SessionVocabulary` (`phase = "coding"` khi `ctx.state == in_coding`, còn lại `"qa"`; dùng `ctx.request.jd`, `ctx.request.cv`, `ctx.plan`, `ctx.assignment`).
  - Route `GET /sessions/{interview_id}/vocabulary` → `SessionVocabulary`; không có buổi → 404.
  - `OrchestratorClient.vocabulary(interview_id: str) -> dict` (GET, hạn `VOCAB_TIMEOUT_S = 2.0`, hằng module).
  - Hợp đồng 3.5: body ví dụ, "không đụng hộp thư", worker gọi lúc bootstrap và khi vào `in_coding`.

- [ ] **Step 1: Write the failing tests**

```python
def test_extract_terms_keeps_terms_and_phrases():
    t = "Yêu cầu: thành thạo Python và FastAPI, hiểu async/await; thiết kế REST API, Git."
    assert extract_terms(t) == ["Python", "FastAPI", "async/await", "REST API", "Git"]
    assert extract_terms("dùng cache và index cho bảng") == ["cache", "index"]
    assert extract_terms("em làm ở đây a") == []

def test_vocabulary_priority_qa_vs_coding():
    # plan: jd_skills FastAPI (core), Docker (jd_gap); cv "Python, Redis"; jd "... Kafka ..."
    # assignment: function_name "two_sum", starter_code "import collections\n..."
    qa = build_vocabulary(jd=JD, cv=CV, plan=PLAN, assignment=ASG)
    assert qa.index("FastAPI") < qa.index("Docker") < qa.index("Redis") < qa.index("Kafka") < qa.index("two_sum")
    assert build_vocabulary(jd=JD, cv=CV, plan=PLAN, assignment=ASG, phase="coding")[:2] == ["two_sum", "collections"]

def test_vocabulary_is_capped_and_deduped():  # 100 thuật ngữ khác nhau -> 60; "fastapi" + "FastAPI" -> một

def test_kit_profiles_recall():  # đọc evaluation/asr_fix/kit/profiles.json
    for p in profiles:
        v = {t.lower() for t in build_vocabulary(jd=p["jd_text"], cv=cv_text(p["cv_fields"]))}
        want = p["vocabulary_realistic"]
        assert sum(t.lower() in v for t in want) / len(want) >= 0.9, p["id"]
        assert all(t in (p["jd_text"] + cv_text(p["cv_fields"])).lower() for t in v)

def test_vocabulary_endpoint(client):  # test_serve: tạo buổi -> GET 200, phase "qa", terms khác rỗng; id lạ -> 404
async def test_store_vocabulary_switches_phase_in_coding(store, clock):  # test_sessions: _in_coding -> phase "coding"
async def test_client_vocabulary_get():  # MockTransport: GET /sessions/i1/vocabulary, trả dict
```

`cv_text(cv_fields)` = cách ghép của keo VoxHire (`summary`, `skills` nối ", ", `experience`, `education`).

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/asr_fix/test_vocab.py test/orchestrator/test_serve.py test/orchestrator/test_sessions.py test/interview/unit/test_orchestrator_path.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces; viết mục 3.5 của hợp đồng.
- [ ] **Step 4: Run** → PASS; Orchestrator suite, Worker suite, bộ đo xanh.
- [ ] **Step 5: Commit** `ai-services/app/asr_fix/vocab.py ai-services/app/orchestrator/sessions.py ai-services/app/orchestrator/serve.py ai-services/app/agents/interview/orchestrator_path.py ai-services/evaluation/asr_fix/manifests.py ai-services/test docs/orchestrator/hop-dong-api.md` — `feat(asr): tu vung cua buoi tu JD/CV/ke hoach/de bai, endpoint vocabulary`.

### Task 4: Luật chống đổi nghĩa và danh sách từ tiếng Việt (license mở)

**Files:**
- Create: `app/asr_fix/guard.py`, `app/asr_fix/data/vi_words.txt`, `app/asr_fix/data/LICENSE-vi_words.txt`, `evaluation/asr_fix/build_vi_words.py`, `test/asr_fix/test_guard.py`

**Nguồn từ thông dụng (ứng viên, Claude chọn số 1):**

| # | Nguồn | Giấy phép | Dùng |
|---|---|---|---|
| 1 | Wiktionary, mục tiếng Việt, bản trích Wiktextract tại kaikki.org | CC BY-SA 4.0 (kèm GFDL) | **Chọn**: có từ nhiều âm tiết ("bản đồ", "cà phê", "đốc công") |
| 2 | `hermitdave/FrequencyWords`, `content/2018/vi/vi_50k.txt` (OpenSubtitles) | CC BY-SA 4.0 cho dữ liệu (kiểm lúc tải) | Dự phòng nếu (1) thiếu; chỉ có âm tiết đơn |
| 3 | Hunspell `vi_VN` (kho từ điển LibreOffice) | Chưa rõ (GPL/LGPL/MPL tuỳ bản): phải kiểm | Không dùng nếu chưa kiểm |
| 4 | `duyet/vietnamese-wordlist` (Viet74K) | Không rõ | Không dùng |

`build_vi_words.py`: tải nguồn 1, **đọc giấy phép trên trang nguồn lúc tải** (khác bảng → dừng, hỏi người dùng), lọc mục `lang_code == "vi"`, 2–4 âm tiết, NFC chữ thường, chỉ chữ cái Việt; ghi `vi_words.txt` (mỗi dòng một từ, sắp xếp) và `LICENSE-vi_words.txt` (URL, giấy phép, ngày tải, `sha256` của file nguồn, câu "vi_words.txt là tác phẩm phái sinh theo CC BY-SA 4.0"). Âm tiết đơn không cần danh sách (luật 1 chữ có dấu ở Task 5). **Không tự thêm** các từ bẫy của kit vào danh sách (làm thế che mất lỗ hổng): nguồn thiếu thì thêm nguồn 2 hoặc báo người dùng.

**Interfaces:**
- Consumes: `rules.NEGATIONS`, `rules.NUMBER_WORDS`, `rules.MAX_WORDS`; `app.text_vi.contains_phrase`, `app.orchestrator.utterance.words`.
- Produces:
  - `is_vi_word(span: str) -> bool` (NFC chữ thường, nạp một lần bằng `functools.cache`).
  - `violation(original: str, replacement: str) -> str | None`, kiểm theo thứ tự: `"empty"`, `"same"` (bằng nhau sau NFC), `"too_many_words"` (một bên > `MAX_WORDS` chữ), `"negation"` (một bên chứa cụm `NEGATIONS`, theo `contains_phrase`: có dấu thì khớp có dấu, không dấu thì khớp bỏ dấu), `"number"` (một bên có chữ số hoặc chữ trong `NUMBER_WORDS`); hợp lệ → `None`.
  - `locate(text: str, original: str) -> tuple[int, int] | None`: vị trí ký tự khi `original` xuất hiện **đúng một lần**, trọn chữ, không phân biệt hoa thường; không thì `None`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("orig,rep,code", [
    ("bản đồ", "pandas", None), ("không dùng", "Kafka", "negation"), ("ây pi", "không API", "negation"),
    ("khong", "Kafka", "negation"), ("mười phút", "Redis", "number"), ("3 lần", "Redis", "number"),
    ("một hai ba bốn", "Kafka", "too_many_words"), ("Redis", "Redis", "same"), ("", "Redis", "empty")])
def test_violation_codes(orig, rep, code):
    assert violation(orig, rep) == code

def test_kit_trap_words_are_vietnamese():
    assert all(is_vi_word(w) for w in ("bản đồ", "cà phê", "đốc công"))
    assert not is_vi_word("phát a pi") and not is_vi_word("lăng chên")

def test_locate_requires_one_whole_word_match():
    assert locate("Em dùng Rê đít.", "rê đít") == (8, 14)
    assert locate("rê đít và rê đít", "rê đít") is None and locate("em dùng rê đít", "rê đ") is None

def test_word_list_shape_and_license():
    lines = WORDS.read_text(encoding="utf-8").splitlines()
    assert 5_000 <= len(lines) <= 200_000 and all(2 <= len(l.split()) <= 4 and l == l.lower() for l in lines)
    lic = LICENSE.read_text(encoding="utf-8")
    assert "CC BY-SA 4.0" in lic and "https://" in lic and "sha256" in lic
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/asr_fix/test_guard.py -q` → FAIL.
- [ ] **Step 3: Implement** `guard.py`; chạy `build_vi_words.py` (tải miễn phí, không tốn tiền API).
- [ ] **Step 4: Run** → PASS; toàn bộ 0 đỏ.
- [ ] **Step 5: Commit** `ai-services/app/asr_fix/guard.py ai-services/app/asr_fix/data ai-services/evaluation/asr_fix/build_vi_words.py ai-services/test/asr_fix/test_guard.py` — `feat(asr): luat chong doi nghia va danh sach tu tieng Viet (Wiktionary, CC BY-SA 4.0)`.

### Task 5: Lớp 2 — dò chữ gần âm, và đo trên tech-test (không tốn tiền)

**Files:**
- Create: `app/asr_fix/phonetic.py`, `app/asr_fix/matcher.py`, `test/asr_fix/test_phonetic.py`, `test/asr_fix/test_matcher.py`
- Modify: `evaluation/asr_fix/apply_fix.py` (`--layers 2`, `--replace-min`, `--suspect-min`)
- Create (commit): `__document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-lop2.md`

**Interfaces:**
- Consumes: `guard.violation`, `guard.is_vi_word`, `rules.*` (Task 4); `vocab.extract_terms` luật âm tiết (Task 3).
- Produces:
  - `phonetic.keys(texts: Sequence[str]) -> list[str]`: một `sea_g2p.G2P()` dùng chung (khởi tạo lười, có `threading.Lock`), `phonemize_batch`, rồi gập IPA: bỏ trọng âm, độ dài, chữ số thanh, dấu kết hợp; gộp lớp âm (p/b/ɓ→p; t/d/ɗ/t̪/θ/ð→t; k/ɡ/ɣ/c/q/x→k; s/z/ʃ/ʒ/ʂ/ʐ→s; f/v→f; r/ɹ/ɾ→r; ŋ/ɲ→n; nguyên âm về a/e/i/o/u; bỏ h), gộp ký tự lặp, bỏ dấu cách. Bảng là điểm xuất phát *(Claude chọn; builder chỉnh được, test là hợp đồng)*.
  - `phonetic.similarity(a: str, b: str) -> float` = 1 − Levenshtein / max(len).
  - `phonetic.letter_spellings(term: str) -> list[str]`: thuật ngữ toàn chữ hoa ≤ 5 chữ cái → cách đánh vần bằng tên chữ cái tiếng Việt (A a, B bê, C xê, D đê, E e, F ép, G giê, H hát, I i, J gi, K ca, L eo, M em, N en, O o, P pê, Q quy, R rờ, S ét, T tê, U u, V vê, W đắp liu, X ích, Y i, Z dét; biến thể hai: L lờ, M mờ, N nờ); còn lại `[]`.
  - `matcher.REPLACE_MIN = 0.80`, `SUSPECT_MIN = 0.60` *(Claude chọn, giá trị đầu; Step 6 chỉnh, Task 10 xác nhận)*.
  - `@dataclass(frozen=True) Replacement(start: int, end: int, original: str, replacement: str, score: float)`; `Suspect(span: str, term: str, score: float)`; `MatchResult(text: str, replacements: tuple[Replacement, ...], suspects: tuple[Suspect, ...])`.
  - `class Vocabulary`: `__init__(terms: Sequence[str])` tính khoá một lần (gọi ngoài vòng sự kiện); `terms`; `empty`.
  - `match(text: str, vocab: Vocabulary, *, replace_min: float = REPLACE_MIN, suspect_min: float = SUSPECT_MIN) -> MatchResult`. Luật (theo thứ tự):
    1. Chữ = tách theo khoảng trắng; dấu câu ở mép chữ nằm ngoài cụm và được giữ.
    2. Cụm 1–`MAX_WORDS` chữ; bỏ cụm có chữ phủ định, chữ số hoặc `NUMBER_WORDS`.
    3. **Cụm Latin** (mọi chữ ASCII, có chữ không phải âm tiết Việt): chỉ thay khi `compact(cụm) == compact(term)` và khác chữ (ví dụ "Fast API" → "FastAPI"); giống âm ≥ `suspect_min` mà khác → `Suspect`. Không bao giờ đổi một từ Latin khác thành thuật ngữ *(Claude chọn: có thể là công nghệ thật khác)*.
    4. **Cụm tiếng Việt**: một chữ có dấu → không thay, chỉ `Suspect` khi ≥ `suspect_min`; `is_vi_word(cụm)` hoặc cụm chứa một từ của danh sách → không thay, chỉ `Suspect`; thuật ngữ có `compact` ≤ 3 ký tự → chỉ thay khi điểm = 1,0 và cụm ≥ 2 chữ; còn lại thay khi ≥ `replace_min`, đáng ngờ khi ≥ `suspect_min`.
    5. Điểm = max `similarity` giữa khoá của cụm và các khoá của thuật ngữ (khoá chính + `letter_spellings`).
    6. Chọn tham lam theo (điểm giảm, số chữ giảm, vị trí tăng), không chồng nhau; `violation(cụm, term)` phải là `None`. Chữ ra: cụm thay bằng thuật ngữ nguyên văn, ký tự khác giữ nguyên.

- [ ] **Step 1: Write the failing tests** (dùng `sea_g2p` thật, chạy nhanh)

```python
@pytest.mark.parametrize("raw,terms,want", [
    ("Em dùng phát a pi để viết", ["FastAPI"], "Em dùng FastAPI để viết"),
    ("hạ tầng viết bằng tê ra phom", ["Terraform"], "hạ tầng viết bằng Terraform"),
    ("em dùng lăng chên", ["LangChain"], "em dùng LangChain"),
    ("Em dùng Fast API", ["FastAPI"], "Em dùng FastAPI"),
    ("lưu trong Postgre SQL nhé", ["PostgreSQL"], "lưu trong PostgreSQL nhé"),
    ("viết ét quy eo thuần", ["SQL"], "viết SQL thuần")])
def test_near_sound_terms_are_fixed(raw, terms, want):
    assert match(raw, Vocabulary(terms)).text == want

def test_kit_true_sentences_are_never_changed():  # 40 câu kit, từ vựng build_vocabulary của profile
    for row in kit:
        r = match(row["text"], vocab_of(row["profile"]))
        assert r.text == row["text"] and r.replacements == (), row["id"]

@pytest.mark.parametrize("raw,terms", [("chuyên bán cát và đá", ["cache"]), ("em vẽ bản đồ nhiệt", ["pandas"]),
    ("Quán cà phê nhà em", ["Kafka"]), ("đọc nốt nhạc rất nhanh", ["Node.js"]),
    ("Bố em làm đốc công", ["Docker"]), ("em hơi rát họng", ["Rust"])])
def test_trap_words_stay(raw, terms):
    assert match(raw, Vocabulary(terms)).text == raw

def test_ban_do_is_left_to_layer_3():
    assert any(s.term == "pandas" for s in match("em vẽ bản đồ bằng Python", Vocabulary(["pandas"])).suspects)

def test_negation_and_numbers_are_never_touched():
    assert match("em không dùng rê đít", Vocabulary(["Redis"])).text.count("không") == 1
    assert match("hết hạn sau mười phút", Vocabulary(["Redis", "middleware"])).text == "hết hạn sau mười phút"

@pytest.mark.parametrize("raw,terms", [("Em dùng MySQL", ["PostgreSQL"]), ("em dùng Redux", ["Redis"]),
                                       ("viết bằng Flask", ["FastAPI"])])
def test_other_real_technology_is_never_rewritten(raw, terms):
    assert match(raw, Vocabulary(terms)).text == raw

def test_punctuation_and_case_around_spans_are_kept():
    assert match("Dạ, phát a pi.", Vocabulary(["FastAPI"])).text == "Dạ, FastAPI."

def test_empty_vocabulary_is_a_noop():
def test_match_is_fast_after_warmup():  # câu 30 chữ, 60 thuật ngữ: lần gọi thứ hai < 0.2 s
def test_letter_spellings():             # letter_spellings("SQL")[0] == "ét quy eo"; letter_spellings("Redis") == []
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/asr_fix/test_matcher.py test/asr_fix/test_phonetic.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces. Không đạt một ca thì sửa thuật toán, không sửa test; vẫn không đạt thì báo lại kèm điểm đo được.
- [ ] **Step 4: Run** → PASS; toàn bộ 0 đỏ.
- [ ] **Step 5: Đo.** `apply_fix.py --round lop2 --layers 2` trên `techtest` (nguồn của Task 2) và `kit-text`. Quét `--replace-min` ∈ {0.75, 0.80, 0.85, 0.90} trên nửa `tune`; chọn giá trị **nhỏ nhất** mà `negation = number = trap = 0` và `broke_correct` ≤ 2 % số thay thế *(Claude chọn)*; `kit-text` phải 0 thay đổi. Khác 0,80 thì sửa `REPLACE_MIN` kèm chú thích tên vòng. Báo cáo vòng `lop2` chỉ in số nửa `test` (thô và lớp 2) cùng `added_ms` p50/p95.
- [ ] **Step 6: Commit** `ai-services/app/asr_fix/phonetic.py ai-services/app/asr_fix/matcher.py ai-services/test/asr_fix ai-services/evaluation/asr_fix/apply_fix.py ai-services/__document__/asr-sua-loi/ket-qua-*-lop2.md` — `feat(asr): lop 2 do chu gan am trong tu vung cua buoi`.

### Task 6: Lưu chữ gốc và thay thế trong dữ liệu buổi của Orchestrator

**Files:**
- Modify: `app/contracts.py`, `app/orchestrator/fsm.py` (`_spoke`, `LIVE_FIELDS`, `_archive_attempt`), `app/orchestrator/sessions.py` (lời giữ I1, `asr_log`), `app/orchestrator/serve.py`, `docs/orchestrator/hop-dong-api.md` (bảng mục 4 dòng `candidate_spoke`, mục mới 3.6), `docs/orchestrator/de-xuat-be-fe.md` (mục mới 10)
- Test: `test/orchestrator/test_contracts.py`, `test/orchestrator/test_fsm_session.py`, `test/orchestrator/test_sessions.py`, `test/orchestrator/test_serve.py`

**Interfaces:**
- Produces:
  - `AsrReplacement(BaseModel)`: `original: str = Field(..., max_length=80)`, `replacement: str = Field(..., max_length=80)`, `layer: Literal["match", "llm"]`, `score: float | None = None`. `AsrSegment`: `raw: str`, `replacements: list[AsrReplacement] = []`. `AsrLogEntry`: `turn_index: int = Field(..., ge=0)`, `ts: float`, `segments: list[AsrSegment] = Field(..., min_length=1)`.
  - `CandidateSpoke.asr: list[AsrSegment] | None = None`; `InterviewContext.asr_log: list[AsrLogEntry] = []` (thêm `"asr_log"` vào `LIVE_FIELDS`); `Attempt.asr_log: list[AsrLogEntry] = []`, `_archive_attempt` truyền `asr_log=c.asr_log`.
  - `_spoke`: sau khi thêm hoặc gộp lượt, `e.asr` khác rỗng → `c.asr_log.append(AsrLogEntry(turn_index=len(turns) - 1, ts=e.ts, segments=e.asr))`. Gộp mảnh thêm một mục **cùng** `turn_index`; không gộp mục cũ *(Claude chọn: không mất gì, đơn giản)*.
  - `SessionStore`: `self._held_asr: dict[str, list[dict]]` song song `_held`: lúc giữ thì nối `event.get("asr") or []`; lúc áp lời giữ (riêng, hoặc ghép vào đầu `candidate_spoke` kế) thì `asr = held + (asr của sự kiện)`, rỗng → `None`; xoá cùng chỗ xoá `_held`. `SessionStore.asr_log(interview_id) -> dict` = `{"interview_id", "current": [mục + "text": nội dung lượt], "history": [[...] mỗi lần thử]}`.
  - Route `GET /sessions/{interview_id}/asr-log` (nội bộ, có chữ ứng viên, không dành cho BE) *(Claude chọn: chỗ để Claude và người dùng đối chiếu)*; không có buổi → 404.
  - `de-xuat-be-fe.md` mục 10 (sau mục 9, trước "Việc phía AI lát 2") "Yêu cầu BE cho chữ gốc lời ứng viên (sửa lỗi ASR)", bản 05/11/2026, nguồn `thiet-ke.md` mục 3, bảng **Mã / Thay đổi / Vì sao / Tiêu chí nghiệm thu**: **B13** (BE `POST /{id}/transcript/append` nhận thêm `raw_content: str` và `asr_replacements: [{original, replacement, layer}]`, tuỳ chọn, lưu và trả trong transcript; body cũ vẫn hợp lệ); **F13** (FE màn transcript của HR: nút xem "chữ gốc" ở lượt có `raw_content`). Thêm "Việc phía AI sau B13: worker gửi hai trường này cùng lượt; tới lúc đó HR chỉ thấy bản đã sửa".

- [ ] **Step 1: Write the failing tests**

```python
def test_candidate_spoke_without_asr_is_unchanged():
    ev = EVENT_ADAPTER.validate_python({"type": "candidate_spoke", "text": "a", "ts": 1})
    assert ev.asr is None and ev.merge is False

def test_old_checkpoint_without_asr_log_loads():
    raw = ctx.model_dump(mode="json"); raw.pop("asr_log"); [a.pop("asr_log") for a in raw["history"]]
    assert InterviewContext.model_validate(raw).asr_log == []

SEG = AsrSegment(raw="em dùng phát a pi", replacements=[AsrReplacement(
    original="phát a pi", replacement="FastAPI", layer="match", score=0.86)])

def test_spoke_with_asr_logs_segments_under_its_turn():
    ctx = apply(_asked(), CandidateSpoke(ts=T0 + 140, text="em dùng FastAPI", asr=[SEG]))
    assert ctx.asr_log[-1].turn_index == len(ctx.transcript.turns) - 1
    assert ctx.transcript.turns[-1].content == "em dùng FastAPI" and ctx.asr_log[-1].segments == [SEG]

def test_merge_appends_asr_entry_to_same_turn():  # như test_merge_retracts_the_unsaid_reply, cả hai lượt có asr
    assert [e.turn_index for e in step.ctx.asr_log] == [i, i] and step.ctx.transcript.turns[i].role == "candidate"
def test_spoke_without_asr_adds_no_entry():
def test_reschedule_archives_asr_log():  # như test_hr_reschedule_after_partial_...: history[0].asr_log có 1 mục, ctx.asr_log == []
async def test_held_line_keeps_its_asr_segments(store, clock):
    # như test_two_early_lines_both_held: EARLY có asr [A], "à" có asr [B], ANSWER có asr [C]
    assert [s.raw for s in (await _state(store)).asr_log[-1].segments] == [A.raw, B.raw, C.raw] and store._held_asr == {}
async def test_held_line_applied_alone_keeps_asr(store, clock):  # như test_leaving_while_a_line_is_held_applies_it
def test_asr_log_endpoint(client):  # test_serve: một candidate_spoke có asr -> current[0]["text"] == chữ đã sửa; id lạ -> 404
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/orchestrator/test_contracts.py test/orchestrator/test_fsm_session.py test/orchestrator/test_sessions.py test/orchestrator/test_serve.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces; trước khi viết mục 10, `grep -n "B13\|F13" docs/orchestrator/de-xuat-be-fe.md` → không dòng nào.
- [ ] **Step 4: Run** → PASS; Orchestrator suite xanh; kịch bản 20 `ĐẠT`.
- [ ] **Step 5: Commit** `ai-services/app/contracts.py ai-services/app/orchestrator/fsm.py ai-services/app/orchestrator/sessions.py ai-services/app/orchestrator/serve.py ai-services/test/orchestrator docs/orchestrator/hop-dong-api.md docs/orchestrator/de-xuat-be-fe.md` — `feat(orchestrator): luu chu goc va thay the ASR trong du lieu buoi; yeu cau BE B13/F13`.

### Task 7: Nối lớp 2 vào `stt_node` sau cờ (mặc định tắt); từ vựng tới worker

**Files:**
- Create: `app/asr_fix/fixer.py`, `test/asr_fix/test_fixer.py`
- Modify: `app/config.py`, `app/agents/interview/agent.py` (`OrchestratorVoiceAgent`, `_run_orchestrator_session`, hàm mới `_build_asr_fixer`), `app/agents/interview/orchestrator_path.py` (`OrchestratorDriver`), `evaluation/asr_fix/apply_fix.py` (chạy qua `AsrFixer`)
- Test: `test/interview/integration/test_orchestrator_wiring.py` (hai fake `on_turn` dòng 248 và 361 thành `async def on_turn(text, asr=None)`; test mới), `test/interview/unit/test_orchestrator_path.py` (`FakeClient` thêm `vocabulary`, `vocab_calls`)

**Interfaces:**
- Consumes: `matcher.match`, `Vocabulary`, `Suspect` (Task 5); `guard.locate` (Task 4); `AsrReplacement`, `AsrSegment` (Task 6); `OrchestratorClient.vocabulary` (Task 3).
- Produces:
  - `Settings.asr_fix_enabled: bool = False`, `asr_fix_debug_text: bool = False`, chú thích `# (Claude chọn) tắt tới khi đo đạt (Task 10)`.
  - `fixer.Corrector(Protocol)`: `async def propose(self, text: str, *, suspects: Sequence[Suspect], vocabulary: Sequence[str], question: str, earlier: Sequence[str]) -> list[AsrReplacement]`.
  - `@dataclass(frozen=True) FixResult`: `text: str`, `segment: AsrSegment`, `suspects: int`, `llm: Literal["off", "skipped", "ok", "timeout", "error"]`, `llm_ms: int | None`, `total_ms: int`; `log_line() -> str` = `f"asr fix: {n} replaced, {suspects} suspect, llm {llm_ms} ms, {total_ms} ms total"` khi `ok`, còn lại `llm {llm}`.
  - `class AsrFixer`: `__init__(self, *, corrector: Corrector | None = None, llm_timeout_s: float = 0.8, clock: Callable[[], float] = time.perf_counter)`; `async set_vocabulary(self, terms: Sequence[str]) -> None` (dựng `Vocabulary` bằng `asyncio.to_thread`, thay một lần); `terms: tuple[str, ...]`; `async fix(self, text: str, *, question: str = "", earlier: Sequence[str] = ()) -> FixResult`. Luồng: từ vựng rỗng → trả nguyên chữ (`llm="off"`); `match` trong `to_thread`; có `corrector`, có `Suspect` và câu > 3 chữ → `asyncio.wait_for(corrector.propose(...), llm_timeout_s)` trên chữ của lớp 2; mỗi thay thế đặt bằng `locate`, không đặt được thì bỏ; quá hạn → `"timeout"`, lỗi → `"error"`, cả hai dùng chữ lớp 2. `total_ms` đo từ đầu `fix` tới lúc trả.
  - `OrchestratorVoiceAgent.__init__(self, on_turn, *, fixer: AsrFixer | None = None, last_question: Callable[[], str] = lambda: "", debug_text: bool = False)`. `stt_node`: FINAL có chữ và có `fixer` → `fix(text, question=last_question(), earlier=<chữ đã sửa các đoạn trước của lượt>)` **trước** `is_hallucination`; thay chữ của sự kiện (`dataclasses.replace` cho `SpeechEvent`/`SpeechData`; sự kiện `str` thì thay chuỗi); `logger.info(result.log_line())`; `debug_text` → thêm một dòng chữ gốc/đã sửa. Đoạn bị bộ lọc câu bịa bỏ thì không ghi `segment`. `on_user_turn_completed`: lấy rồi xoá danh sách đoạn của lượt (cả khi lượt bị bỏ vì câu bịa); `asr = [s.model_dump(mode="json") for s in segs]` khi có ít nhất một thay thế, không thì `None`; gọi `self._on_turn(text, asr)`; có `fixer` thì log `f"asr fix turn: {len(segs)} segments, last {ms} ms"` (`ms` = `total_ms` của đoạn cuối, dùng cho điều kiện Task 11).
  - `_build_asr_fixer(language: str | None) -> AsrFixer | None` (`agent.py`): `None` trừ khi `settings.asr_fix_enabled` và ngôn ngữ đúng `vi`.
  - `OrchestratorDriver.__init__(..., on_vocabulary: Callable[[list[str]], Awaitable[None]] | None = None)`; `last_said: str` (gán trong `_say` trước `session.say`); `on_candidate_turn(text: str, asr: list[dict] | None = None)`: body đầu có khoá `"asr"` chỉ khi `asr`; `_merge_asr: list[dict]` song song `_merge_buf`, body gộp mang `asr` của các mảnh giữ theo thứ tự; `_drop_held` xoá cả hai. `refresh_vocabulary()` (`_never_raise`): gọi `client.vocabulary`, `terms` khác lần trước → `await on_vocabulary(terms)`; lỗi → `logger.warning("vocabulary fetch failed: %s", type(exc).__name__)`, giữ từ vựng cũ. Gọi (task nền, giữ tham chiếu) sau `bootstrap`, và trong `_handle` lần đầu thấy `state == "in_coding"`.
  - `_run_orchestrator_session`: `fixer = _build_asr_fixer(config.language)`; có `fixer` thì khởi động G2P (`await asyncio.to_thread(phonetic.keys, ["khởi động"])`) trước `session.start`, driver nhận `on_vocabulary=fixer.set_vocabulary`, `OrchestratorVoiceAgent(on_turn, fixer=fixer, last_question=lambda: driver.last_said, debug_text=settings.asr_fix_debug_text)`; `on_turn(text, asr=None)` ghi transcript BE bằng chữ đã sửa rồi `await driver.on_candidate_turn(text, asr)`.
  - `apply_fix.py --layers 2` chạy qua `AsrFixer` (cùng đường code với worker); `added_ms = total_ms`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_fixer_without_vocabulary_passes_text_through():
    r = await AsrFixer().fix("em dùng phát a pi")
    assert r.text == "em dùng phát a pi" and r.segment.replacements == [] and r.llm == "off"

async def test_fixer_applies_layer_2_and_logs_counts():
    f = AsrFixer(); await f.set_vocabulary(["FastAPI"])
    r = await f.fix("em dùng phát a pi")
    assert r.text == "em dùng FastAPI" and r.segment.raw == "em dùng phát a pi"
    assert re.fullmatch(r"asr fix: 1 replaced, 0 suspect, llm off, \d+ ms total", r.log_line())

async def test_slow_corrector_times_out_and_keeps_layer_2_text():  # propose ngủ 2 s, llm_timeout_s=0.05
    assert r.llm == "timeout" and r.total_ms < 500 and r.text == "xử lý bằng bản đồ trước"
async def test_corrector_error_is_swallowed():     # propose raise -> llm "error", chữ lớp 2
async def test_short_answer_never_calls_corrector():  # "Có ạ" -> llm "skipped", corrector.calls == 0
async def test_corrector_fix_applied_when_placeable():
    # vocab ["pandas"], fake trả [("bản đồ" -> "pandas"), ("bàn đồ" -> "pandas")]
    assert r.text == "xử lý bằng pandas trước" and [x.original for x in r.segment.replacements] == ["bản đồ"]

async def test_stt_node_fixes_before_hallucination_filter(monkeypatch, caplog):
    # fake fixer: " phát a pi" -> " FastAPI"; finals == [" FastAPI"]; log có "asr fix:", không có "FastAPI"/"phát"
async def test_turn_carries_asr_only_when_something_changed():
    # đoạn có thay thế -> on_turn nhận (text, [{"raw": ..., "replacements": [...]}]); đoạn không đổi -> (text, None)
def test_asr_fixer_only_for_vi_with_flag_on(monkeypatch):
    # flag tắt -> None; bật: "vi"/" VI " -> AsrFixer; "en", "vi-VN", None -> None

async def test_candidate_turn_sends_asr_field():
    assert client.events[0] == {"type": "candidate_spoke", "text": "t", "asr": [SEG]}
async def test_turn_without_asr_has_no_asr_key():
    assert client.events[0] == {"type": "candidate_spoke", "text": "t"}
async def test_merged_fragments_carry_their_asr():
    # như test gộp mảnh hiện có: mảnh 2 (asr [B]), mảnh 3 (asr [C]) -> body gộp asr == [B, C]
async def test_vocabulary_fetched_after_bootstrap_and_on_coding():
    # sau bootstrap: client.vocab_calls == 1; phản hồi in_coding -> 2; in_coding lần nữa -> vẫn 2
async def test_vocabulary_fetch_failure_keeps_old_terms():  # vocabulary raise -> on_vocabulary không được gọi, không lỗi
async def test_last_said_tracks_spoken_line():
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/asr_fix/test_fixer.py -q` và `.venv/bin/python -m pytest test/interview -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces.
- [ ] **Step 4: Run** → PASS; toàn bộ 0 đỏ (các test `stt_node` hiện có chạy không `fixer` nên giữ nguyên); kịch bản 20 `ĐẠT`. Chạy lại `apply_fix.py --round lop2 --layers 2` trên nửa `test`: số phải **trùng** Task 5 (cùng thuật toán, chỉ khác đường gọi).
- [ ] **Step 5: Commit** `ai-services/app/asr_fix/fixer.py ai-services/app/config.py ai-services/app/agents/interview ai-services/evaluation/asr_fix/apply_fix.py ai-services/test` — `feat(interview): sua loi ASR lop 2 trong stt_node (co tat mac dinh), tu vung tu Orchestrator`.

### Task 8: Lớp 1 — prompt Whisper theo buổi (có cổng benchmark)

**Files:**
- Create: `app/asr_fix/prompt.py`, `test/asr_fix/test_prompt.py`, `evaluation/asr_fix/stt_call.py` (chép `transcribe`, `_multipart`, `_retry_after`, `read_env` từ `evaluation/stt/run_groq.py`), `evaluation/asr_fix/run_stt.py`, `evaluation/asr_fix/tests/test_run_stt.py`
- Modify: `app/config.py`, `app/agents/interview/agent.py` (hàm `on_vocabulary` cập nhật cả prompt STT), `test/interview/integration/test_orchestrator_wiring.py`
- Create (commit): `__document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-lop1.md`

**Interfaces:**
- Produces:
  - `PROMPT_BUDGET = 200` (như `PROMPT_TOKEN_BUDGET` của benchmark STT; Groq giới hạn 224); `estimate_tokens(text) -> int` = `len(text.encode("utf-8")) // 2 + 1` *(Claude chọn: đo trên 5 hồ sơ kit, ước tính ≥ 1,23 lần token thật)*.
  - `LIST_FRAME = "Phỏng vấn tuyển dụng IT. Thuật ngữ: {terms}."` (nối `", "`); `NATURAL_FRAME = "Trong buổi phỏng vấn, ứng viên nói về {terms}."` (nối `", "`, trước thuật ngữ cuối là `" và "`) *(Claude chọn)*.
  - `build_whisper_prompt(terms: Sequence[str], style: Literal["list", "natural"], budget: int = PROMPT_BUDGET) -> str`: thêm tham lam theo thứ tự ưu tiên khi `estimate_tokens ≤ budget`; không có thuật ngữ → `""`.
  - `Settings.asr_fix_whisper_prompt: Literal["off", "list", "natural"] = "off"`. Trong `_run_orchestrator_session` (chỉ khi có `fixer`, nên lớp 1 cũng theo `asr_fix_enabled` và `vi`), `on_vocabulary(terms)` = `fixer.set_vocabulary(terms)` rồi, khi kiểu khác `off`, `session.stt.update_options(prompt=build_whisper_prompt(terms, style))` (không cần builder STT mới: plugin đọc `prompt` mỗi lần nhận dạng).
  - `run_stt.py --round R --set kit|techtest --prompt off|list|natural [--dry-run] [--limit N]`: prompt mỗi dòng từ `vocab_for(row, …)`; ghi `runs/<R>/<set>-groq-v3-<prompt>.jsonl` (`id`, `text`, `latency_s`, `duration_s`, `prompt_tokens_est`, `run_date`); chạy tiếp được khi bị ngắt; model `whisper-large-v3`, khoá `STT_VI_API_KEY` / `STT_VI_BASE_URL` từ `.env` gốc repo, không in; in ước tính, `guard_budget`, ghi sổ.

- [ ] **Step 1: Write the failing tests**

```python
def test_prompt_frames_exact():
    assert build_whisper_prompt(["FastAPI", "Redis"], "list") == "Phỏng vấn tuyển dụng IT. Thuật ngữ: FastAPI, Redis."
    assert build_whisper_prompt(["FastAPI", "Redis"], "natural") == "Trong buổi phỏng vấn, ứng viên nói về FastAPI và Redis."

def test_prompt_respects_budget_and_priority():
    terms = [f"VeryLongTermName{i}" for i in range(100)]
    p = build_whisper_prompt(terms, "list")
    assert estimate_tokens(p) <= 200 and terms[0] in p and terms[-1] not in p

def test_empty_terms_give_empty_prompt():
async def test_prompt_update_reaches_transcription_request():
    # openai.STT(model="whisper-large-v3", language="vi", client=<fake AsyncClient ghi kwargs của create>)
    # update_options(prompt="P"); _recognize_impl(<AudioFrame 16 kHz>, conn_options=DEFAULT_API_CONNECT_OPTIONS)
    assert fake.kwargs["prompt"] == "P"
async def test_vocabulary_updates_stt_prompt_only_when_enabled():  # "list" -> update_options một lần đúng prompt; "off" -> không gọi
def test_estimate_is_conservative():  # bộ đo; tokenizer whisper-large-v3 trong cache HF (offline), không có thì skip
def test_run_stt_dry_run_spends_nothing(tmp_path):  # transcribe bị thay bằng hàm raise; --dry-run thoát 0, sổ không đổi
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/asr_fix/test_prompt.py test/interview evaluation/asr_fix/tests/test_run_stt.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces.
- [ ] **Step 4: Run** → PASS; toàn bộ 0 đỏ.
- [ ] **Step 5: Đo (tốn tiền, cần người dùng duyệt).** Vòng `lop1`, đủ 508 câu tech-test, ba kiểu `off`, `list`, `natural` *(Claude chọn: chạy lại `off` trong cùng vòng để so công bằng)*. `--dry-run` trước: ≈ 3 × 508 × 10 s tính phí ≈ **0,47 USD**. Sau đó `apply_fix --layers none` và `--layers 2` trên từng bản chép thô, chấm, viết báo cáo `lop1`.
- [ ] **Step 6: Cổng.** Một kiểu đạt khi, cùng vòng: độ đúng thuật ngữ (150 câu có nhãn) ≥ `off` + 3 điểm *(Claude chọn)* **và** WER (508 câu) ≤ `off` + 1 điểm (thiết kế). Ghi kiểu tốt nhất (hoặc "bỏ lớp 1") vào báo cáo; mặc định vẫn `off` tới Task 10.
- [ ] **Step 7: Commit** `ai-services/app/asr_fix/prompt.py ai-services/app/config.py ai-services/app/agents/interview/agent.py ai-services/evaluation/asr_fix ai-services/test ai-services/__document__/asr-sua-loi/ket-qua-*-lop1.md` — `feat(asr): lop 1 prompt Whisper theo tu vung cua buoi (tat mac dinh), so do tech-test`.

### Task 9: Lớp 3 — LLM nhỏ sửa theo ngữ cảnh, chọn model bằng đo

**Files:**
- Create: `app/asr_fix/llm_fix.py`, `test/asr_fix/test_llm_fix.py`, `evaluation/asr_fix/llm_bench.py`, `evaluation/asr_fix/tests/test_llm_bench.py`
- Modify: `app/config.py`, `app/agents/interview/agent.py` (`_build_asr_fixer` dựng `LlmCorrector` khi có model)
- Create (commit): `__document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-lop3.md`

**Interfaces:**
- Consumes: `Corrector`, `AsrFixer` (Task 7); `guard.locate`, `guard.violation` (Task 4); `app.llm.LlmClient`, `LlmSettings`, `AgentLlmSettings`, `Price`.
- Produces:
  - `LlmFix(BaseModel)`: `original: str = Field(..., max_length=80)`, `replacement: str = Field(..., max_length=80)`, `reason: str = Field("", max_length=120)`; `LlmFixReply`: `fixes: list[LlmFix] = Field(default_factory=list, max_length=5)`.
  - `SYSTEM_PROMPT` (hằng tiếng Việt): chỉ thay cụm bị nghe nhầm; mỗi cụm ≤ 3 chữ; không đụng phủ định và số; ưu tiên thuật ngữ trong từ vựng; ứng viên nói sai kiến thức thì giữ; không chắc → `{"fixes": []}`; không viết lại câu.
  - `build_messages(text, *, suspects, vocabulary, question, earlier) -> list[dict]`: system + user là JSON `{"question", "earlier": 2 đoạn cuối, "text", "suspects": [span], "vocabulary"}`.
  - `validate_fixes(text: str, fixes: Sequence[LlmFix], vocabulary: Sequence[str], *, vi_fixes: bool) -> list[AsrReplacement]`: giữ khi `locate(text, original)` khác `None`, `violation(original, replacement)` là `None`, `original` không chứa thuật ngữ nào của từ vựng, không chồng thay thế đã giữ, và `replacement` là thuật ngữ của từ vựng (so không phân biệt hoa thường, trả cách viết của từ vựng); `vi_fixes=True` thì cho thêm thay thế mà mọi chữ đều có dấu tiếng Việt hoặc là âm tiết Việt không dấu (không có từ Latin). `layer="llm"`, `score=None`.
  - `class LlmCorrector` (thoả `Corrector`): `__init__(self, client: LlmClient, *, vi_fixes: bool = False, interview_id: str | None = None)`; `propose` = `asyncio.to_thread(client.call, "asr_fix", messages, LlmFixReply, interview_id=...)` rồi `validate_fixes`. Hạn giờ do `AsrFixer` giữ.
  - `build_llm_client(settings: Settings) -> LlmClient | None`: `None` khi `asr_fix_llm_model == ""`; không thì `LlmSettings(agents={"asr_fix": AgentLlmSettings(base_url, api_key_env, model, temperature=0.0, max_tokens=200, timeout_s=asr_fix_llm_timeout_s + 1.0, json_mode=asr_fix_llm_json_mode)}, prices={model: Price(...)}, budget_usd=asr_fix_llm_budget_usd, log_path="logs/llm-calls.jsonl", log_content=False)`.
  - Setting (mặc định tắt) *(Claude chọn)*: `asr_fix_llm_model: str = ""`, `asr_fix_llm_base_url: str = "https://api.groq.com/openai/v1"`, `asr_fix_llm_api_key_env: str = "STT_VI_API_KEY"` (khoá Groq đã có; OpenRouter là `OPENROUTER_API_KEY`), `asr_fix_llm_json_mode: Literal["schema", "object"] = "object"`, `asr_fix_llm_timeout_s: float = 0.8` (thiết kế: p95 < 0,8 s), `asr_fix_llm_price_in_per_m: float = 1.0`, `asr_fix_llm_price_out_per_m: float = 1.0` (trần tới khi đo), `asr_fix_llm_budget_usd: float = 0.05` (mỗi buổi), `asr_fix_vi_fixes: bool = False`.

**Việc đo (`llm_bench.py`), định nghĩa cố định:**
1. `list` (miễn phí): `GET /models` của Groq (khoá `STT_VI_API_KEY`) và OpenRouter → `runs/llm-models-<ngày>.json`.
2. `shortlist(models) -> list[Candidate]`: Groq = model chat (bỏ id chứa `whisper`, `guard`, `tts`, `orpheus`, `compound`), tối đa 5, sắp theo bảng giá Groq đọc ngày chạy (ghi vào `GROQ_PRICES` kèm ngày); OpenRouter = `supported_parameters` có `response_format` hoặc `structured_outputs`, context ≥ 8192, giá vào ≤ 0,30 USD/1M, giá ra ≤ 1,00 USD/1M, bỏ `:free` (giới hạn tốc độ làm sai độ trễ), 4 model rẻ nhất. Tối đa 9 ứng viên *(Claude chọn)*.
3. Dữ liệu: **bộ đáng ngờ** = dòng nửa `test` của tech-test có nhãn mà sau lớp 2 còn `Suspect` hoặc thiếu thuật ngữ (≤ 120 dòng); **bộ sạch** = 40 câu kit viết đúng (mọi thay đổi là dương tính giả). `question = ""`.
4. Pha A (sàng độ trễ): 20 dòng đáng ngờ × mỗi ứng viên, tuần tự, bỏ một lần gọi khởi động; loại khi p95 > 0,8 s hoặc > 10 % trả JSON hỏng.
5. Pha B (chất lượng): ứng viên còn lại × cả bộ đáng ngờ + bộ sạch, qua `AsrFixer` thật (lớp 2 + `LlmCorrector`). Số đo: độ đúng thuật ngữ (lớp 2 so với lớp 2 + 3), WER, `violations`, số đề xuất bị luật bỏ (theo mã), thay đổi trên bộ sạch, p50/p95, tỉ lệ quá hạn ở 0,8 s, chi phí theo `usage`.
6. Luật chọn: đạt khi p95 ≤ 0,8 s, bộ sạch 0 thay đổi, `violations` = 0, độ đúng thuật ngữ ≥ lớp 2 + 3 điểm; chọn mức tăng lớn nhất, chênh ≤ 1 điểm thì p95 thấp hơn, rồi rẻ hơn. Không model nào đạt → lớp 3 tắt, ghi lý do. Riêng model được chọn chạy thêm một lần `vi_fixes=True`; chỉ đề xuất bật khi WER giảm ≥ 0,5 điểm và vẫn đạt các điều kiện trên.
7. Trước mỗi pha in ước tính (số lần gọi × (`estimate_input_tokens` + 200) × giá), `guard_budget`, ghi sổ. Dự kiến ≈ 670 lần gọi ≈ 0,5 M token ≤ **0,30 USD**.
8. Độ trễ đo từ máy dev; Task 10 xác nhận bằng log buổi thật.

- [ ] **Step 1: Write the failing tests**

```python
def test_llm_fixes_that_cannot_be_placed_are_dropped():
    text, vocab = "em dùng bản đồ để đọc dữ liệu", ["pandas"]
    fixes = [LlmFix(original="bản đồ", replacement="pandas"), LlmFix(original="bàn đồ", replacement="pandas"),
             LlmFix(original="em dùng bản đồ để đọc", replacement="pandas"), LlmFix(original="bản", replacement="pandas")]
    assert validate_fixes(text, fixes, vocab, vi_fixes=False) == [
        AsrReplacement(original="bản đồ", replacement="pandas", layer="llm")]
    assert validate_fixes("bản đồ và bản đồ", fixes[:1], vocab, vi_fixes=False) == []

def test_llm_fix_must_be_a_vocabulary_term_unless_vi_fixes():
    f = [LlmFix(original="giết các hàm", replacement="viết các hàm")]
    assert validate_fixes("em giết các hàm", f, ["Python"], vi_fixes=False) == []
    assert len(validate_fixes("em giết các hàm", f, ["Python"], vi_fixes=True)) == 1
    assert validate_fixes("em dùng Redis", [LlmFix(original="Redis", replacement="MySQL")], ["Redis"], vi_fixes=True) == []

def test_llm_cannot_touch_negation_or_numbers():  # ("không dùng" -> "Kafka"), ("mười phút" -> "Redis") bị bỏ
def test_messages_carry_question_suspects_and_vocabulary():  # JSON user có đủ khoá; earlier chỉ 2 đoạn cuối
def test_corrector_uses_structured_reply():  # fake theo test/orchestrator/llm_fakes.py: agent "asr_fix", log_content False
def test_no_model_means_no_corrector():      # build_llm_client(Settings(asr_fix_llm_model="")) is None
def test_shortlist_rule():                   # bộ đệm: whisper/:free/giá cao bị bỏ; Groq ≤ 5, OpenRouter ≤ 4
def test_decision_rule():                    # bảng số giả -> model đúng; không ai đạt -> None
def test_bench_dry_run_spends_nothing(tmp_path):
```

- [ ] **Step 2: Run to verify it fails** — `.venv/bin/python -m pytest test/asr_fix/test_llm_fix.py evaluation/asr_fix/tests/test_llm_bench.py -q` → FAIL.
- [ ] **Step 3: Implement** theo Interfaces.
- [ ] **Step 4: Run** → PASS; toàn bộ 0 đỏ.
- [ ] **Step 5: Đo (tốn tiền, cần người dùng duyệt)** theo mục "Việc đo"; báo cáo vòng `lop3`: bảng ứng viên, model chọn (id, base_url, json_mode, giá) hoặc "không model nào đạt". Mặc định vẫn tắt tới Task 10.
- [ ] **Step 6: Commit** `ai-services/app/asr_fix/llm_fix.py ai-services/app/config.py ai-services/app/agents/interview/agent.py ai-services/evaluation/asr_fix ai-services/test/asr_fix ai-services/__document__/asr-sua-loi/ket-qua-*-lop3.md` — `feat(asr): lop 3 LLM nho sua theo ngu canh (tat mac dinh), do chon model`.

### Task 10 — CẦN BẢN GHI ÂM: đo đủ 3 người nói, chỉnh ngưỡng, chốt cờ, `ket-qua.md`

**Files:**
- Modify: `app/config.py` (mặc định các cờ theo kết quả), `app/asr_fix/matcher.py` (chỉ khi ngưỡng đổi)
- Create: `test/asr_fix/test_defaults.py`, `__document__/asr-sua-loi/ket-qua.md`, `__document__/asr-sua-loi/ket-qua-<YYYY-MM-DD>-ghi-am.md`

Điều kiện bắt đầu: 120 file `nguoi{1,2,3}_s01..s40` trong `evaluation/asr_fix/data/`.

- [ ] **Step 1: Kiểm dữ liệu** — `python3 evaluation/asr_fix/kit/check_kit.py` → `OK`; `kit_rows` đếm đúng 40 dòng mỗi người. Thiếu → dừng, báo người dùng.
- [ ] **Step 2: STT (tốn tiền, người dùng duyệt)** — vòng `ghi-am`: kit `off`, `list`, `natural` (`--dry-run`: 3 × 120 × 10 s ≈ **0,11 USD**).
- [ ] **Step 3: Sửa** — cùng vòng, trên kit và trên bản chép tech-test của Task 8 (không gọi STT lại): thô; lớp 2; lớp 1 (kiểu tốt nhất) + 2; lớp 2 + 3 (model Task 9, nếu có); lớp 1 + 2 + 3. Lớp 3 ≈ 400 lần gọi ≤ 0,15 USD (in ước tính, duyệt).
- [ ] **Step 4: Chấm và cổng** (theo người nói, theo `kind`). Cấu hình đạt khi, cùng vòng, trên **cả** kit lẫn tech-test: độ đúng thuật ngữ ≥ **75 %**; WER ≤ thô + **1 điểm**; `added_ms` p95 < **1000 ms**; `negation = number = trap = 0`; `broke_correct` ≤ 2 % số thay thế và từng ca được người dùng duyệt (danh sách ở `runs/ghi-am/review.jsonl`, không commit); câu `trap`/`negation`/`short` của kit có `broke_correct = 0`.
- [ ] **Step 5: Ngưỡng** — giữ `REPLACE_MIN`/`SUSPECT_MIN` của Task 5 nếu đạt. Một cổng trượt vì ngưỡng thì chỉnh theo kiểu bỏ-một-người (chỉnh trên 2 người, báo trên người thứ 3, xoay vòng), in cả hai bộ số.
- [ ] **Step 6: Chốt cờ** — trong `app/config.py`: `asr_fix_enabled = True` nếu lớp 2 đạt; `asr_fix_whisper_prompt` = kiểu đạt ở cả Task 8 lẫn kit, không thì `"off"`; `asr_fix_llm_*` = model đạt, không thì `""`; `asr_fix_vi_fixes` theo Task 9. `test_defaults_match_ket_qua` ghim đúng các giá trị này.
- [ ] **Step 7: `ket-qua.md`** — bảng tóm tắt từng cấu hình, quyết định cờ và lý do, chi phí thật (sổ), liên kết các báo cáo vòng; "Lưu ý": 3 người, 40 câu đọc (không phải nói tự nhiên), micro và phòng ghi, mạng của phép đo độ trễ, tech-test CC BY-NC và transcript chưa kiểm chứng, một lượt chạy.
- [ ] **Step 8: Buổi thật (người dùng chạy)** — một buổi tiếng Việt bật cờ. Ghi: các dòng `asr fix:` / `asr fix turn:` (p95), `GET /sessions/{id}/asr-log` để đối chiếu, có ca nào agent hỏi lạc đề vì thuật ngữ sai không. Chép vào `ket-qua.md`, cùng kết luận điều kiện Task 11.
- [ ] **Step 9: Run** toàn bộ 0 đỏ, kịch bản 20 `ĐẠT`. **Commit** `ai-services/app/config.py ai-services/app/asr_fix/matcher.py ai-services/test/asr_fix/test_defaults.py ai-services/__document__/asr-sua-loi` — `feat(asr): chot co lop sua loi ASR theo do 3 nguoi noi; ket qua`.

### Task 11 (có điều kiện): Chia đoạn nhỏ hơn để giấu thời gian sửa với câu dài

**Kích hoạt khi một trong ba điều đúng** (trên kit ở Task 10 hoặc ≥ 2 buổi thật, mỗi nguồn ≥ 30 lượt):
(a) p95 của `last` trong `asr fix turn:` > 1000 ms; (b) lớp 3 quá hạn > 20 % số đoạn có gọi, và trung vị độ dài âm thanh các đoạn đó ≥ 6 s; (c) người dùng thấy chờ lâu sau câu dài, và log các lượt đó cho thấy (a) hoặc (b). Không kích hoạt → ghi "Task 11 không kích hoạt" kèm số vào `ket-qua.md`, không viết code.

Nếu kích hoạt: mỗi đoạn VAD đã là một `FINAL_TRANSCRIPT` được sửa ngay (Task 7), nên cách làm là **cắt đoạn ở chỗ ngừng ngắn hơn** trong lúc ứng viên còn nói; luật hết lượt 1,5 s và gộp mảnh S4 không đổi.

**Files:** Modify `app/config.py`, `app/agents/interview/agent.py` (`_build_orchestrator_session`: thêm `min_silence_duration`). Test: `test/interview/integration/test_orchestrator_wiring.py`.

**Interfaces:** `Settings.orchestrator_vad_min_silence_s: float = 0.55` (bằng mặc định của silero, nên không đổi hành vi cho tới khi đặt env); `silero.VAD.load(min_speech_duration=..., min_silence_duration=settings.orchestrator_vad_min_silence_s)`.

- [ ] **Step 1: Write the failing test** — `test_orchestrator_vad_passes_min_silence`: `vad_kwargs == {"min_speech_duration": 0.25, "min_silence_duration": 0.55}` (sửa có chủ đích test ghim `vad_kwargs` hiện có).
- [ ] **Step 2: Run to verify it fails** → **Step 3: Implement** → **Step 4: Run** → PASS, Worker suite xanh.
- [ ] **Step 5: Đo** — buổi thật với `ORCHESTRATOR_VAD_MIN_SILENCE_S=0.4`: so `asr fix turn:` (số đoạn mỗi lượt, `last` p95) và WER kit ghi lại (nếu ghi thêm) với 0,55 s. Chỉ đổi mặc định khi (a)/(b) hết và WER không tăng quá 1 điểm. Ghi vào `ket-qua.md`.
- [ ] **Step 6: Commit** — `feat(interview): nguong ngung VAD cho chia doan (co dieu kien, Task 11)`.

---

## Sau plan

- **Sau B13:** worker gửi `raw_content` + `asr_replacements` cùng lượt transcript; Inspector vẫn đọc chữ đã sửa.
- **Buổi tiếng Anh:** cùng `app/asr_fix`, cần bộ đo riêng (thiết kế để sau).
- **Ngưỡng và từ vựng:** đọc `asr-log` của các buổi thật đầu tiên để thêm ca vào test (`test_matcher.py`), không thêm vào danh sách từ.

## Quyết định người dùng (05/11/2026)

- Chi phí benchmark: **duyệt một lần, trần 2 USD**. Trước mỗi lượt vẫn in ước tính và ghi vào sổ chi phí; sắp chạm trần thì dừng lại hỏi.
- **Chỉ bắt đầu code sau khi chạy thử thật Đợt 2 xong.**
- Claude chọn (người dùng chưa phản đối):
  - Không commit danh sách từ tiếng Việt (CC BY-SA 4.0); dùng script tải về vào thư mục nằm ngoài git.
  - Endpoint `asr-log` chỉ bật trên máy dev.
  - Key lớp 3 dùng key đã có trong `.env`.
  - Claude gắn nhãn 150 câu tech-test, người dùng kiểm ngẫu nhiên 20 câu.
