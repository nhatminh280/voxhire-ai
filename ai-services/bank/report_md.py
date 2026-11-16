"""`report`: BAO-CAO.md, tổng hợp `report.json` của mọi bài trong `bank/problems/` thành các bảng cho luận văn (tiếng Việt, thuật ngữ giữ tiếng Anh).

    write_bao_cao(problems_root, out) -> số bài trong báo cáo

Chỉ ĐỌC các `report.json` / `problem.json` đã có (không gọi judge, không chạy gói bài), nên cùng đầu vào cho cùng đầu ra. Chỉ có số đếm, tỉ lệ kèm tử / mẫu, và mã bài / mã lời giải / mã test:
không code, không dữ liệu test. Các mục:
  1. Tổng quan từng bài   cấp, chủ đề, số test theo nhóm, giới hạn thời gian python / js, ngôn ngữ (kèm ngôn ngữ bị bỏ và lý do), trạng thái, lý do hỏng
  2. Kill rate            vòng 0 (trước test có mục tiêu) so với baseline test gốc (public+private) và gốc+generated; kill rate cuối (lạc quan); tương đương, unverified, vòng,
                          original_killers_unresolved
  3. Loại nhầm            của mình so với baseline (test gốc ở bước 1), slow_only, nhãn truly_wrong, step6_exclusions
  4. Mục chờ người duyệt  mã lời giải theo bài
  5. Cách đo, 6. Giới hạn / caveat   (cố định)
Mỗi bảng có dòng Tổng GỘP SỐ ĐẾM (Σ tử / Σ mẫu) trên các bài có khối số liệu đó, không trung bình các tỉ lệ. Khối chưa chạy (bài hỏng giữa chừng, chưa kiểm định) hiện "—", không bịa số 0.
Báo cáo cũ (gói đã đổi sau lần kiểm định) được đánh dấu ở cột trạng thái; báo cáo hỏng / chưa có cũng vậy.
"""
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from bank.build import BuildError, approval_state, problem_label, read_report, stale_files
from bank.schema import ProblemMeta, Report
from bank.verify.pipeline import _atomic_write
from bank.verify.steps import GROUPS

DASH = "—"
SHOW_FILES = 3  # số file lệch tối đa trong ô trạng thái
REASON_CHARS = 300

NOT_VERIFIED = "chưa kiểm định"
BAD_REPORT = "report.json không hợp lệ"
BAD_PROBLEM = "problem.json không hợp lệ"


@dataclass
class _Row:
    pid: str
    meta: "ProblemMeta | None"
    report: "Report | None"
    status: str  # ô trạng thái
    outcome: str  # pass | fail | none (chưa có báo cáo dùng được)
    stale: list[str] = field(default_factory=list)
    approval: str = "none"  # approved | outdated | none (`build.approval_state`)


def _cell(text: object) -> str:
    """Một ô bảng markdown: bỏ xuống dòng / tab, thoát `|`."""
    return " ".join(str(text).split()).replace("|", "\\|")


def _cut(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _pct(killed: int, total: int) -> str:
    return DASH if total == 0 else f"{killed / total:.1%} ({killed}/{total})"


def _load(child: Path) -> "_Row | None":
    problem = child / "problem.json"
    if not problem.is_file():
        return None
    try:
        meta: "ProblemMeta | None" = ProblemMeta.model_validate_json(problem.read_bytes())
    except (ValidationError, OSError, ValueError):
        meta = None
    pid = meta.id if meta else problem_label(child)
    try:
        report = read_report(child)
    except BuildError:
        return _Row(pid, meta, None, BAD_REPORT, "none", approval=approval_state(meta, None) if meta else "none")
    if meta is None:
        return _Row(pid, None, report, BAD_PROBLEM, "none")
    approval = approval_state(meta, report)
    if report is None:
        return _Row(pid, meta, None, NOT_VERIFIED, "none", approval=approval)
    stale = stale_files(child, report)
    shown = ", ".join(stale[:SHOW_FILES]) + (f" (+{len(stale) - SHOW_FILES})" if len(stale) > SHOW_FILES else "")
    return _Row(pid, meta, report, report.status + (f" (báo cáo cũ: {shown})" if stale else ""), report.status, stale, approval)


def _table(headers: list[str], rows: list[list[str]], total: "list[str] | None") -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(" --- " for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_cell(c) for c in row) + " |")
    if total is not None:
        lines.append("| " + " | ".join(f"**{_cell(c)}**" if i == 0 else _cell(c) for i, c in enumerate(total)) + " |")
    return "\n".join(lines)


def _sum_pairs(pairs: "list[tuple[int, int]]") -> str:
    return _pct(sum(k for k, _ in pairs), sum(d for _, d in pairs)) if pairs else DASH


# ---------------------------------------------------------------- các bảng

def _overview(rows: list[_Row]) -> str:
    headers = ["Mã", "Cấp / độ khó", "Chủ đề", "Test sample/basic/edge/large", "Test có mục tiêu", "TL python / js (ms)", "Ngôn ngữ", "Trạng thái", "Lý do (khi fail)"]
    body, sums, targeted, counts = [], {g: 0 for g in GROUPS}, 0, 0
    for r in rows:
        rep, meta = r.report, r.meta
        tests = rep.tests if rep and rep.tests else None
        if tests:
            counts += 1
            for g in GROUPS:
                sums[g] += tests.get(g, 0)
            targeted += rep.targeted or 0
        timing = rep.timing if rep else None
        langs = DASH
        if rep and rep.languages:
            langs = ", ".join(rep.languages)
            if rep.languages_dropped:
                langs += " (" + "; ".join(f"bỏ {lang}: {_cut(why, 160)}" for lang, why in rep.languages_dropped.items()) + ")"
        body.append([
            r.pid, f"{meta.level} / {meta.difficulty}" if meta else DASH, ", ".join(meta.topics) if meta else DASH,
            "/".join(str(tests.get(g, 0)) for g in GROUPS) if tests else DASH, str(rep.targeted or 0) if tests and rep else DASH,
            f"{timing.time_limit_ms.get('python', DASH)} / {timing.time_limit_ms.get('javascript', DASH)}" if timing else DASH,
            langs, r.status, _cut("; ".join(rep.fail_reasons), REASON_CHARS) if rep and rep.status == "fail" and rep.fail_reasons else DASH,
        ])  # fmt: skip
    passed, failed = sum(r.outcome == "pass" for r in rows), sum(r.outcome == "fail" for r in rows)
    total = ["Tổng", DASH, DASH, "/".join(str(sums[g]) for g in GROUPS) if counts else DASH, str(targeted) if counts else DASH, DASH, DASH, f"pass {passed}, fail {failed}", DASH]
    return _table(headers, body, total)


def _kill(rows: list[_Row]) -> str:
    headers = [
        "Mã", "W chạy được", "Kill rate vòng 0 (trước test có mục tiêu)", "Baseline gốc (public+private)", "Baseline gốc+generated", "Kill rate cuối (lạc quan)",
        "Tương đương (có thể)", "Unverified", "Vòng (test có mục tiêu)", "original_killers_unresolved",
    ]  # fmt: skip
    body, r0, bo, bg, fin, acc = [], [], [], [], [], {"w": 0, "eq": 0, "un": 0, "rounds": 0, "ou": 0}
    for r in rows:
        k = r.report.kill if r.report else None
        if k is None:
            body.append([r.pid] + [DASH] * (len(headers) - 1))
            continue
        h0 = k.round_history[0] if k.round_history else None
        pairs = {
            "r0": (h0.killed, h0.denominator) if h0 else None,
            "bo": (k.baseline_original.killed, k.baseline_original.denominator), "bg": (k.baseline_generated.killed, k.baseline_generated.denominator),
            "fin": (k.killed, k.denominator),
        }  # fmt: skip
        for lst, key in ((r0, "r0"), (bo, "bo"), (bg, "bg"), (fin, "fin")):
            if pairs[key] is not None:
                lst.append(pairs[key])
        acc["w"] += k.w_runnable
        acc["eq"] += len(k.equivalent)
        acc["un"] += len(k.unverified)
        acc["rounds"] += k.rounds
        acc["ou"] += len(k.original_killers_unresolved)
        body.append([
            r.pid, str(k.w_runnable), _pct(*pairs["r0"]) if pairs["r0"] else DASH, _pct(*pairs["bo"]), _pct(*pairs["bg"]), _pct(*pairs["fin"]),
            str(len(k.equivalent)), str(len(k.unverified)), str(k.rounds), str(len(k.original_killers_unresolved)),
        ])  # fmt: skip
    have = bool(fin)
    total = ["Tổng", str(acc["w"]) if have else DASH, _sum_pairs(r0), _sum_pairs(bo), _sum_pairs(bg), _sum_pairs(fin)] + [str(acc[k]) if have else DASH for k in ("eq", "un", "rounds", "ou")]
    return _table(headers, body, total)


def _exclusions(r: _Row) -> "tuple[int, int] | None":
    """(đã khai, đã áp dụng) của `step6_exclusions`: từ báo cáo nếu bước 6 đã chạy, không thì từ problem.json (chưa áp dụng được gì: áp dụng = 0)."""
    if r.report and r.report.false_reject:
        ex = r.report.false_reject.exclusions
        return len(ex), sum(e.applied for e in ex)
    return (len(r.meta.step6_exclusions), 0) if r.meta else None


def _exclusion_cell(declared: int, applied: int, ran: bool) -> str:
    return str(declared) if not ran or applied == declared else f"{declared} (áp dụng {applied})"


def _reject(rows: list[_Row]) -> str:
    headers = ["Mã", "Loại nhầm của mình", "Loại nhầm baseline (test gốc, bước 1)", "slow_only", "truly_wrong (nhãn)", "step6_exclusions"]
    body, ours, base, acc = [], [], [], {"slow": 0, "tw": 0, "ex": 0, "ap": 0, "n": 0}
    for r in rows:
        f = r.report.false_reject if r.report else None
        ex = _exclusions(r)
        if ex:
            acc["ex"] += ex[0]
            acc["ap"] += ex[1]
        cell = _exclusion_cell(*ex, ran=f is not None) if ex else DASH
        if f is None:
            body.append([r.pid, DASH, DASH, DASH, DASH, cell])
            continue
        acc["n"] += 1
        ours.append((len(f.false_reject), f.evaluated))
        base.append((f.baseline_rejected, f.baseline_total))
        acc["slow"] += len(f.slow_only)
        acc["tw"] += len(f.truly_wrong)
        body.append([r.pid, _pct(*ours[-1]), _pct(*base[-1]), str(len(f.slow_only)), str(len(f.truly_wrong)), cell])
    have = acc["n"] > 0
    total = ["Tổng", _sum_pairs(ours), _sum_pairs(base), str(acc["slow"]) if have else DASH, str(acc["tw"]) if have else DASH, _exclusion_cell(acc["ex"], acc["ap"], ran=have)]
    return _table(headers, body, total)


def _review(rows: list[_Row]) -> str:
    out: list[str] = []
    for r in rows:
        k = r.report.kill if r.report else None
        f = r.report.false_reject if r.report else None
        items = [
            ("Có thể tương đương (loại khỏi mẫu số, chờ người duyệt)", k.equivalent if k else []),
            ("unverified (còn sống, thiếu bằng chứng để gọi là tương đương)", k.unverified if k else []),
            ("original_killers_unresolved (một ca gốc diệt được nhưng chưa thành test có mục tiêu)", k.original_killers_unresolved if k else []),
            ("survivors (còn sống, tính trong mẫu số)", k.survivors if k else []),
            ("Loại nhầm của mình (false rejection)", [x.id for x in f.false_reject] if f else []),
            ("truly_wrong (nhãn, KHÔNG loại khỏi tỉ lệ)", f.truly_wrong if f else []),
        ]
        lines = [f"- {label}: " + ", ".join(f"`{i}`" for i in ids) for label, ids in items if ids]
        if lines:
            out += [f"### {r.pid}", *lines, ""]
    return "\n".join(out).rstrip() if out else "Không có mục nào chờ duyệt."


METHOD = """\
- **Nguồn số liệu.** `report.json` do `verify` ghi cho từng bài; báo cáo này chỉ tổng hợp lại, không đo thêm. Dòng **Tổng** gộp số đếm (Σ tử số / Σ mẫu số) trên các bài có khối số liệu đó,
  không phải trung bình các tỉ lệ. `—` nghĩa là bước đó chưa chạy cho bài này (không phải 0).
- **Kill rate** = số lời giải sai bị bộ test diệt / mẫu số. W = lời giải sai của nguồn (CodeContests, biên dịch được) và `wrong/*` do Claude viết (trừ `slow`). Mẫu số = W chạy được trừ các lời giải
  "có thể tương đương": còn sống sau bộ test, giống `brute` ở mọi input nhỏ, giống `ref_a` ở mọi input lớn, qua mọi test và mọi ca gốc đã chuyển, không thiếu bằng chứng nào. "Bị diệt" = có một test mà
  kết quả không `ok` (quá hạn, lỗi chạy, quá bộ nhớ, sai kiểu) hoặc `ok` nhưng sai theo checker của bài.
- **Kill rate vòng 0** = chỉ bộ test ban đầu (ví dụ của đề + generator), trước mọi test có mục tiêu. **Kill rate cuối** = sau tối đa 3 vòng thêm test có mục tiêu (input phân biệt lời giải còn sống với
  `brute` / `ref_a` / ca gốc). Đây là số lạc quan (xem caveat); so sánh với baseline nên dùng vòng 0.
- **Baseline gốc (public+private)** = cùng W, cùng loại trừ "tương đương", cùng mẫu số, nhưng chỉ chạy test gốc của nguồn (đã chuyển thành lời gọi hàm), mỗi ca gốc một lời gọi. **Baseline gốc+generated**
  thêm các test `generated` hợp lệ của nguồn.
- **Loại nhầm (false rejection) của mình** = lời giải đúng của nguồn bị bộ test của mình loại / số lời giải đã xét (trừ `slow_only`: chỉ quá hạn ở nhóm `large`, và các `step6_exclusions` đã được người
  duyệt, kèm lý do). **Baseline** = lời giải đúng của nguồn bị chính test gốc loại ở bước 1 (mọi lý do) / cả kho lời giải đúng trước khi lọc. `truly_wrong` là NHÃN cho lời giải bị loại nhầm mà có bằng
  chứng thật sự sai (khớp `brute` hoặc đa số kho trên test đó); nó không đổi việc lời giải vẫn tính là loại nhầm.
- **Giới hạn thời gian (TL)** = max(1000, ceil(3 × ref)) ms, `ref` = trung vị 3 lần đo của `ref_a` trên từng test nhóm `large` (và input stress lớn), lấy max; python và javascript riêng; đo trên máy kiểm định.
  Không bao giờ kẹp ở 20 000 ms: vượt thì bài (hoặc ngôn ngữ) bị loại. Gói kho phải chạy `calibrate` trên máy chấm thật để đặt lại.
- **Số test** theo nhóm sample / basic / edge / large, và số test có mục tiêu (nằm trong edge / large, sinh thêm cho lời giải còn sống).
"""

CAVEATS = """\
1. **Tính độc lập yếu.** `ref_a`, `brute`, generator, lời giải sai và lời giải đúng bổ sung đều do cùng một họ model viết (các subagent ngữ cảnh sạch, nhưng vẫn cùng họ model, dễ cùng kiểu sai)
   nên "`ref_a` ≡ `brute`" không phải bằng chứng độc lập hoàn toàn (spec mục 12c.2). Chỉ lời giải và test gốc của nguồn do người viết là độc lập thật.
2. **Lời giải sai của nguồn chủ yếu là C++.** Lỗi tràn số (`int` 32 bit) của C++ không đại diện cho ứng viên Python (số nguyên Python không tràn), nên kill rate trên các lỗi này không nói gì về Python.
   `wrong/*` do Claude viết bù một phần.
3. **Lời giải "có thể tương đương" chờ người duyệt.** Đó là "chưa có input nào phân biệt được", không phải chứng minh. Các lời giải này bị loại khỏi mẫu số: nếu người duyệt thấy chúng thật sự sai thì kill rate
   đang bị thổi phồng. Số `unverified` cũng chờ người duyệt.
4. **Thời gian đo trên một máy** (máy kiểm định); TL ở đây chỉ để so sánh và để BE có giá trị ban đầu. Máy chấm thật phải chạy `calibrate`.
5. **Baseline chạy từng ca gốc riêng (t = 1).** Test gốc nhiều ca (t > 1 trong một file) được tách thành các lời gọi hàm độc lập, nên lỗi chỉ lộ khi nhiều ca chạy nối tiếp (trạng thái dính giữa các ca)
   biến mất ở cả hai phía (baseline và bộ test của mình).
6. **Kill rate cuối là số lạc quan.** Test có mục tiêu được xây từ chính các lời giải sai trong W (input diệt được chính chúng), nên không phải ước lượng trên lời giải sai mới; so sánh với baseline nên
   dựa trên vòng 0.
7. **`truly_wrong` là nhãn yếu.** Nó chỉ là bằng chứng gợi ý cho người duyệt (khớp `brute` hoặc đa số kho), không loại ai khỏi tỉ lệ loại nhầm; chỉ `step6_exclusions` (duyệt tay, có lý do) mới loại.
8. **Mẫu nhỏ.** Mỗi bài chỉ có một W nhỏ; tỉ lệ từng bài rất thô, dòng Tổng gộp đáng tin hơn.
"""


def write_bao_cao(problems_root: Path, out: Path) -> int:
    """Ghi BAO-CAO.md (qua file tạm + đổi tên) và trả số bài trong báo cáo. Không có bài nào (thư mục không có problem.json) → ValueError, không ghi gì."""
    root = Path(problems_root)
    rows = [row for child in sorted(root.iterdir()) if (row := _load(child)) is not None] if root.is_dir() else []
    if not rows:
        raise ValueError(f"no problem found in {root} (a directory with problem.json)")
    rows.sort(key=lambda r: r.pid)
    reports = [r.report for r in rows if r.report and r.report.judge]
    judges = sorted({f"{r.judge.version} (build {r.judge.build_id})" for r in reports})
    verified = max((r.verified_at for r in reports if r.verified_at), default=DASH)
    head = (
        "# Báo cáo kiểm định kho đề\n\n"
        "Sinh bởi `bank/cli.py report` từ `report.json` của từng bài (không sửa tay). Chỉ có số đếm và mã bài / mã lời giải / mã test; không có code hay dữ liệu test.\n\n"
        f"- Số bài: {len(rows)} (pass {sum(r.outcome == 'pass' for r in rows)}, fail {sum(r.outcome == 'fail' for r in rows)}, chưa kiểm định {sum(r.outcome == 'none' for r in rows)}); "
        f"đã duyệt {sum(r.approval == 'approved' for r in rows)}" + (f", duyệt cũ {n_old}" if (n_old := sum(r.approval == "outdated" for r in rows)) else "") + ".\n"
        f"- Judge: {'; '.join(judges) or DASH}. Lần kiểm định mới nhất: {verified}.\n"
    )  # fmt: skip
    text = "\n".join(
        [
            head,
            "## Tổng quan từng bài\n", _overview(rows), "",
            "## Kill rate (lời giải sai)\n", _kill(rows), "",
            "## Loại nhầm lời giải đúng (false rejection)\n", _reject(rows), "",
            "## Mục chờ người duyệt (mã lời giải)\n", _review(rows), "",
            "## Cách đo\n", METHOD,
            "## Giới hạn / caveat\n", CAVEATS,
        ]
    )  # fmt: skip
    _atomic_write(Path(out), text)
    return len(rows)
