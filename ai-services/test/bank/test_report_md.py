"""`write_bao_cao`: BAO-CAO.md tổng hợp từ report.json của mọi bài (Task 8). Chỉ số đếm và mã, không có code / dữ liệu test."""
import json
import re
import shutil

import pytest

from bank import cli
from bank.report_md import write_bao_cao
from bank.verify import pipeline

from .toy import TOY_ID, ToyEnv

SECTIONS = ("Tổng quan từng bài", "Kill rate", "Loại nhầm lời giải đúng", "Sức chứa của judge", "Mục chờ người duyệt", "Cách đo", "Giới hạn / caveat")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def edit_json(path, **changes):
    data = read_json(path)
    data.update(changes)
    path.write_text(json.dumps(data), encoding="utf-8")


def pct(k: int, d: int) -> str:
    return "—" if d == 0 else f"{k / d:.1%} ({k}/{d})"


def render(env: ToyEnv, tmp_path, name: str = "BAO-CAO.md") -> str:
    out = tmp_path / name
    write_bao_cao(env.problems_root, out)
    return out.read_text(encoding="utf-8")


def sections(text: str) -> dict[str, str]:
    parts = re.split(r"^## ", text, flags=re.M)[1:]
    return {part.split("\n", 1)[0].strip(): part for part in parts}


def table(section_text: str) -> list[dict[str, str]]:
    """Bảng markdown đầu tiên của một mục → danh sách dòng {tên cột: ô}."""
    lines = [ln for ln in section_text.splitlines() if ln.startswith("|")]
    assert len(lines) >= 3, "no table"
    cells = lambda ln: [c.strip() for c in re.split(r"(?<!\\)\|", ln.strip())[1:-1]]  # noqa: E731
    header = cells(lines[0])
    assert set(lines[1].replace("|", "").replace(":", "").replace("-", "").strip()) == set(), "second line must be the separator"
    rows = [dict(zip(header, cells(ln), strict=True)) for ln in lines[2:]]
    assert all(len(cells(ln)) == len(header) for ln in lines[2:])
    return rows


def section(text: str, title: str) -> str:
    found = [v for k, v in sections(text).items() if k.startswith(title)]
    assert len(found) == 1, (title, list(sections(text)))
    return found[0]


def clone(env: ToyEnv, name: str, pid: str) -> ToyEnv:
    shutil.copytree(env.dir, env.problems_root / name)
    new = ToyEnv(env.problems_root, env.data_dir, name=name, pid=pid)
    edit_json(new.dir / "problem.json", id=pid)
    edit_json(new.dir / "report.json", problem_id=pid, package_files=pipeline.package_files(new.dir))
    return new


def col(rows: list[dict], needle: str) -> str:
    keys = [k for k in rows[0] if needle in k]
    assert len(keys) == 1, (needle, list(rows[0]))
    return keys[0]


def by_id(rows: list[dict]) -> dict[str, dict]:
    key = col(rows, "Mã")
    return {r[key].strip("*"): r for r in rows}  # dòng tổng in đậm: **Tổng**


# ---------------------------------------------------------------------------------------------------------------- bảng và caveat

def test_bao_cao_table_and_caveats(verified_env, tmp_path):
    env = verified_env
    text = render(env, tmp_path)
    report = read_json(env.dir / "report.json")
    k, fr = report["kill"], report["false_reject"]
    assert text.startswith("# ") and all(any(t.startswith(title) for t in sections(text)) for title in SECTIONS), list(sections(text))

    overview = table(section(text, "Tổng quan từng bài"))
    assert list(by_id(overview)) == [TOY_ID, "Tổng"]  # một bài + dòng tổng
    row = overview[0]
    assert row[col(overview, "Cấp")] == "junior / easy" and row[col(overview, "Chủ đề")] == "dynamic-programming"
    assert row[col(overview, "sample/basic/edge/large")] == "3/10/12/5" and row[col(overview, "có mục tiêu")] == "0" and row[col(overview, "TL")] == f"{report['timing']['time_limit_ms']['python']} / —"
    assert row[col(overview, "Ngôn ngữ")] == "python" and row[col(overview, "Trạng thái")] == "pass" and row[col(overview, "Lý do")] == "—"

    kill = table(section(text, "Kill rate"))
    assert list(by_id(kill)) == [TOY_ID, "Tổng"]
    row = kill[0]
    r0 = k["round_history"][0]
    assert row[col(kill, "vòng 0")] == pct(r0["killed"], r0["denominator"])
    assert row[col(kill, "Baseline gốc (public+private)")] == pct(k["baseline_original"]["killed"], k["baseline_original"]["denominator"])
    assert row[col(kill, "Baseline gốc+generated")] == pct(k["baseline_generated"]["killed"], k["baseline_generated"]["denominator"])
    assert row[col(kill, "cuối")] == pct(k["killed"], k["denominator"]) and "lạc quan" in col(kill, "cuối")  # nhãn: lạc quan (test có mục tiêu xây từ chính các lời giải sai)
    assert row[col(kill, "Tương đương")] == str(len(k["equivalent"])) and row[col(kill, "Unverified")] == str(len(k["unverified"]))
    assert row[col(kill, "Vòng")] == str(k["rounds"]) and row[col(kill, "original_killers_unresolved")] == str(len(k["original_killers_unresolved"]))

    rej = table(section(text, "Loại nhầm lời giải đúng"))
    assert list(by_id(rej)) == [TOY_ID, "Tổng"]
    row = rej[0]
    assert row[col(rej, "của mình")] == pct(len(fr["false_reject"]), fr["evaluated"])
    assert row[col(rej, "baseline")] == pct(fr["baseline_rejected"], fr["baseline_total"])
    assert row[col(rej, "slow_only")] == str(len(fr["slow_only"])) and row[col(rej, "truly_wrong")] == str(len(fr["truly_wrong"])) and "nhãn" in col(rej, "truly_wrong")
    assert row[col(rej, "step6_exclusions")] == "0"

    method = section(text, "Cách đo")
    for needle in ("Kill rate", "baseline", "vòng 0", "max(1000, ceil(3", "false rejection"):
        assert needle in method, needle
    caveats = section(text, "Giới hạn / caveat")
    for needle in ("độc lập yếu", "12c.2", "C++", "tràn số", "Python", "có thể tương đương", "người duyệt", "một máy", "t = 1", "lạc quan", "truly_wrong", "nhãn yếu"):
        assert needle in caveats, needle
    # M4: calibrate đo tập hẹp hơn kiểm định; M7: loại nhầm của mình đo trên lời giải đã qua test gốc (survivorship) nên không ngang hàng với baseline
    assert "calibrate" in caveats and "giới hạn đã calibrate ≤ giới hạn đã kiểm định" in caveats and "stress_large" in caveats
    assert "survivorship" in caveats and "không so ngang hàng" in caveats and "đã qua test gốc" in caveats
    assert text.endswith("\n") and "\t" not in text


def test_bao_cao_has_a_totals_row_with_pooled_counts(verified_env, tmp_path):
    """Dòng tổng gộp số đếm (Σ tử / Σ mẫu), không trung bình các tỉ lệ."""
    env = verified_env
    other = clone(env, "other", "p-9003")
    report = read_json(other.dir / "report.json")
    k = report["kill"]
    k["round_history"][0].update(killed=1, denominator=4)
    k["baseline_original"].update(killed=0, denominator=4)
    k["baseline_generated"].update(killed=2, denominator=4)
    k.update(killed=3, denominator=4, equivalent=["a", "b", "c"], unverified=["u"], rounds=2, original_killers_unresolved=["x", "y"], w_runnable=7)
    report["false_reject"].update(false_reject=[{"id": "solutions/correct/001.py", "tests": ["basic/001"], "failing": 1}], evaluated=4, baseline_rejected=3, baseline_total=6)
    report["false_reject"].update(slow_only=["s1", "s2"], truly_wrong=["solutions/correct/001.py"], exclusions=[{"solution": "correct/002", "reason": "r", "applied": True}, {"solution": "correct/003", "reason": "r", "applied": False}])
    other.dir.joinpath("report.json").write_text(json.dumps(report), encoding="utf-8")
    text = render(env, tmp_path)
    first = read_json(env.dir / "report.json")
    a, b = first["kill"], k

    kill = table(section(text, "Kill rate"))
    assert list(by_id(kill)) == [TOY_ID, "p-9003", "Tổng"]
    total = kill[-1]
    ra, rb = a["round_history"][0], k["round_history"][0]
    assert total[col(kill, "vòng 0")] == pct(ra["killed"] + rb["killed"], ra["denominator"] + rb["denominator"])
    assert total[col(kill, "Baseline gốc (public+private)")] == pct(a["baseline_original"]["killed"] + 0, a["baseline_original"]["denominator"] + 4)
    assert total[col(kill, "Baseline gốc+generated")] == pct(a["baseline_generated"]["killed"] + 2, a["baseline_generated"]["denominator"] + 4)
    assert total[col(kill, "cuối")] == pct(a["killed"] + 3, a["denominator"] + 4)
    assert total[col(kill, "Tương đương")] == str(len(a["equivalent"]) + 3) and total[col(kill, "Unverified")] == str(len(a["unverified"]) + 1)
    assert total[col(kill, "Vòng")] == str(a["rounds"] + 2) and total[col(kill, "original_killers_unresolved")] == str(len(a["original_killers_unresolved"]) + 2)
    assert total[col(kill, "W chạy được")] == str(a["w_runnable"] + 7)
    mean = (a["killed"] / a["denominator"] + 3 / 4) / 2
    pooled = (a["killed"] + 3) / (a["denominator"] + 4)
    assert abs(mean - pooled) > 0.01 and total[col(kill, "cuối")].startswith(f"{pooled:.1%}") and not total[col(kill, "cuối")].startswith(f"{mean:.1%}")  # gộp số đếm, không trung bình tỉ lệ

    rej = table(section(text, "Loại nhầm lời giải đúng"))
    fa = first["false_reject"]
    total = rej[-1]
    assert list(by_id(rej)) == [TOY_ID, "p-9003", "Tổng"]
    assert rej[1][col(rej, "step6_exclusions")] == "2 (áp dụng 1)" and rej[1][col(rej, "slow_only")] == "2" and rej[1][col(rej, "truly_wrong")] == "1"
    assert total[col(rej, "của mình")] == pct(len(fa["false_reject"]) + 1, fa["evaluated"] + 4)
    assert total[col(rej, "baseline")] == pct(fa["baseline_rejected"] + 3, fa["baseline_total"] + 6)
    assert total[col(rej, "slow_only")] == str(len(fa["slow_only"]) + 2) and total[col(rej, "truly_wrong")] == str(len(fa["truly_wrong"]) + 1) and total[col(rej, "step6_exclusions")] == "2 (áp dụng 1)"
    over = table(section(text, "Tổng quan từng bài"))
    assert over[-1][col(over, "sample/basic/edge/large")] == "6/20/24/10"  # số test cộng lại


def test_bao_cao_shows_failed_stale_and_unverified_problems(verified_env, tmp_path):
    env = verified_env
    failed = clone(env, "failed", "p-9003")
    report = read_json(failed.dir / "report.json")
    for block in ("false_reject", "fairness", "capacity"):
        report.pop(block)
    report.update(status="fail", fail_reasons=["step6: 5 of 7 correct solutions | rejected", "step2: second\nline"], languages_dropped={"javascript": "refs/ref_a.js: slow | bad"}, languages=["python"])
    failed.dir.joinpath("report.json").write_text(json.dumps(report), encoding="utf-8")
    stale = clone(env, "stale", "p-9004")
    (stale.dir / "gen" / "generator.py").write_text((stale.dir / "gen" / "generator.py").read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    none = clone(env, "none", "p-9005")
    (none.dir / "report.json").unlink()
    broken = clone(env, "broken", "p-9006")
    (broken.dir / "report.json").write_text("{not json", encoding="utf-8")
    text = render(env, tmp_path)

    over = by_id(table(section(text, "Tổng quan từng bài")))
    status, reason, langs = "Trạng thái", "Lý do", "Ngôn ngữ"
    cols = list(next(iter(over.values())))
    status, reason, langs = (next(c for c in cols if n in c) for n in (status, reason, langs))
    assert over["p-9003"][status] == "fail" and "step6: 5 of 7 correct solutions \\| rejected" in over["p-9003"][reason] and "step2: second line" in over["p-9003"][reason]  # `|` được thoát, xuống dòng thành dấu cách
    assert over["p-9003"][langs] == "python (bỏ javascript: refs/ref_a.js: slow \\| bad)"
    assert over["p-9004"][status] == "pass (báo cáo cũ: gen/generator.py)" and over[TOY_ID][status] == "pass"
    assert over["p-9005"][status] == "chưa kiểm định" and over["p-9006"][status] == "report.json không hợp lệ"

    rej_rows = table(section(text, "Loại nhầm lời giải đúng"))
    rej = by_id(rej_rows)
    mine = col(rej_rows, "của mình")
    assert set(rej) == {TOY_ID, "p-9003", "p-9004", "p-9005", "p-9006", "Tổng"}
    assert {v for k, v in rej["p-9003"].items() if k != col(rej_rows, "Mã")} == {"—", "0"}  # khối chưa chạy: —, không bịa số 0 (chỉ `step6_exclusions` lấy từ problem.json)
    assert rej["p-9005"][mine] == rej["p-9006"][mine] == "—"
    fr = read_json(env.dir / "report.json")["false_reject"]
    assert rej["p-9004"][mine] == pct(len(fr["false_reject"]), fr["evaluated"])  # dòng riêng của báo cáo cũ vẫn hiện số của nó
    assert rej["Tổng"][mine] == pct(len(fr["false_reject"]), fr["evaluated"])  # #42: báo cáo cũ (p-9004) KHÔNG vào dòng tổng gộp; chỉ p-9001 còn mới và có khối


def test_bao_cao_does_not_count_a_stale_report_as_pass_in_headline_or_pooled_totals(verified_env, tmp_path):
    # #42: báo cáo cũ (gói đã đổi sau kiểm định) không còn nói về bài này nữa: đếm riêng, không vào "pass N" và không vào dòng tổng gộp
    env = verified_env
    stale = clone(env, "stale", "p-9004")
    (stale.dir / "gen" / "generator.py").write_text((stale.dir / "gen" / "generator.py").read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    text = render(env, tmp_path)
    head = text.split("\n## ", 1)[0]
    assert "Số bài: 2 (pass 1, fail 0, báo cáo cũ 1, chưa kiểm định 0)" in head, head
    over = table(section(text, "Tổng quan từng bài"))
    assert by_id(over)["Tổng"][col(over, "Trạng thái")] == "pass 1, fail 0, báo cáo cũ 1"
    assert by_id(over)["Tổng"][col(over, "sample/basic/edge/large")] == "3/10/12/5"  # số test của bài còn mới, không gấp đôi
    k = read_json(env.dir / "report.json")["kill"]
    kill = table(section(text, "Kill rate"))
    assert by_id(kill)["Tổng"][col(kill, "cuối")] == pct(k["killed"], k["denominator"]) and by_id(kill)["p-9004"][col(kill, "cuối")] == pct(k["killed"], k["denominator"])
    assert by_id(kill)["Tổng"][col(kill, "W chạy được")] == str(k["w_runnable"])
    note = "Dòng Tổng không gồm 1 báo cáo cũ (p-9004)"
    assert note in section(text, "Kill rate") and note in section(text, "Loại nhầm") and note in section(text, "Sức chứa")
    shutil.rmtree(stale.dir)
    assert "Dòng Tổng không gồm" not in render(env, tmp_path)  # không có báo cáo cũ thì không có ghi chú


def test_bao_cao_shows_the_exam_worst_case_and_the_capacity(verified_env, tmp_path):
    # I3: chấm xấu nhất của một lần thi (Σ (time_limit_ms + 100) over mọi test) hiện cạnh trần 90 s; cỡ thân request thi tính kiểu BE
    env = verified_env
    cap = read_json(env.dir / "report.json")["capacity"]
    text = render(env, tmp_path)
    rows = table(section(text, "Sức chứa của judge"))
    assert list(by_id(rows)) == [TOY_ID, "Lớn nhất"]
    row = by_id(rows)[TOY_ID]
    assert row[col(rows, "Số test")] == str(cap["tests"]) and row[col(rows, "python")] == str(cap["exam_worst_case_ms"]["python"]) and row[col(rows, "javascript")] == "—"
    assert row[col(rows, "Thân request")] == f"{cap['body_bytes'] / 1024 ** 2:.2f}" and row[col(rows, "giá trị JSON của thân")] == str(cap["body_values"])
    assert "90 000" in section(text, "Sức chứa của judge") and "Inspector chờ 2" in section(text, "Sức chứa của judge")
    assert by_id(rows)["Lớn nhất"][col(rows, "python")] == str(cap["exam_worst_case_ms"]["python"])
    # báo cáo cũ hơn I3 (khối capacity không có exam_worst_case_ms) hiện —, không bịa 0
    report = read_json(env.dir / "report.json")
    report["capacity"].pop("exam_worst_case_ms")
    report["capacity"].pop("max_exam_worst_case_ms")
    env.dir.joinpath("report.json").write_text(json.dumps(report), encoding="utf-8")
    row = by_id(table(section(render(env, tmp_path), "Sức chứa của judge")))[TOY_ID]
    assert row["Chấm xấu nhất python (ms)"] == "—"


def test_bao_cao_lists_the_ids_waiting_for_review(verified_env, tmp_path):
    env = verified_env
    report = read_json(env.dir / "report.json")
    report["kill"].update(unverified=["wrong/rare.py"], original_killers_unresolved=["solutions/incorrect/010.py"])
    report["false_reject"].update(truly_wrong=["solutions/correct/004.py"])
    env.dir.joinpath("report.json").write_text(json.dumps(report), encoding="utf-8")
    review = section(render(env, tmp_path), "Mục chờ người duyệt")
    assert TOY_ID in review
    for needle in (report["kill"]["equivalent"][0], "wrong/rare.py", "solutions/incorrect/010.py", "solutions/correct/004.py", "tương đương", "unverified", "original_killers_unresolved", "truly_wrong"):
        assert needle in review, needle
    assert "def " not in review and "[[" not in review


def test_bao_cao_contains_no_code_or_test_data(verified_env, tmp_path):
    env = verified_env
    text = render(env, tmp_path)
    for needle in ("def solution", "import ", "return ", "```", "[[", "1000000000", "[1, -2, 3, 4, -1]", "Kadane", "Tổng đoạn con lớn nhất"):
        assert needle not in text, needle
    assert "super-secret" not in text and str(env.problems_root) not in text and str(env.data_dir) not in text


def test_bao_cao_is_deterministic_and_written_atomically(verified_env, tmp_path):
    first = render(verified_env, tmp_path, "a.md")
    assert render(verified_env, tmp_path, "b.md") == first
    assert [p.name for p in tmp_path.iterdir() if p.suffix != ".md" and p.is_file()] == [] and not list(tmp_path.glob(".*.tmp"))
    out = tmp_path / "deep" / "dir" / "x.md"
    write_bao_cao(verified_env.problems_root, out)
    assert out.read_text(encoding="utf-8") == first


def test_bao_cao_headline_counts_and_judge(verified_env, tmp_path):
    text = render(verified_env, tmp_path)
    report = read_json(verified_env.dir / "report.json")
    head = text.split("\n## ", 1)[0]
    assert "Số bài: 1" in head and "pass 1" in head and "fail 0" in head and "chưa kiểm định 0" in head and "đã duyệt 0" in head
    assert report["judge"]["version"] in head and report["judge"]["build_id"] in head and report["verified_at"] in head


def test_bao_cao_counts_only_approvals_that_match_the_verified_content(verified_env, tmp_path):
    from bank.build import approve_problem

    env = verified_env
    assert "duyệt cũ" not in render(env, tmp_path).split("\n## ", 1)[0]
    approve_problem(env.dir, "reviewer")
    head = render(env, tmp_path).split("\n## ", 1)[0]
    assert "đã duyệt 1" in head and "duyệt cũ" not in head
    edit_json(env.dir / "problem.json", statement={"vi": "đã sửa", "en": "edited"})  # sửa bài rồi kiểm định lại (giả lập): duyệt cũ không còn đúng nội dung
    manifest = read_json(env.dir / "tests" / "manifest.json")
    edit_json(env.dir / "report.json", package_files=pipeline.package_files(env.dir), tests_digest=pipeline.manifest_digest(manifest))
    head = render(env, tmp_path).split("\n## ", 1)[0]
    assert "đã duyệt 0" in head and "duyệt cũ 1" in head


def test_bao_cao_does_not_show_a_failed_report_as_approved(verified_env, tmp_path):
    from bank.build import approve_problem

    env = verified_env
    approve_problem(env.dir, "reviewer")
    assert "đã duyệt 1" in render(env, tmp_path).split("\n## ", 1)[0]
    edit_json(env.dir / "report.json", status="fail", fail_reasons=["step5: x"])  # #43: kiểm định lại rồi trượt: lần duyệt cũ không còn nói về một bài đạt
    head = render(env, tmp_path).split("\n## ", 1)[0]
    assert "đã duyệt 0" in head and "duyệt cũ 1" in head and "pass 0, fail 1" in head


def test_bao_cao_marks_a_manifest_changed_after_verification_as_stale(verified_env, tmp_path):
    (verified_env.dir / "tests" / "manifest.json").write_text("{}", encoding="utf-8")
    over = by_id(table(section(render(verified_env, tmp_path), "Tổng quan từng bài")))
    assert over[TOY_ID][col(list(over.values()), "Trạng thái")] == "pass (báo cáo cũ: tests/manifest.json)"


def test_bao_cao_of_an_empty_root_is_an_error(tmp_path):
    (tmp_path / "problems").mkdir()
    with pytest.raises(ValueError, match="no problem"):
        write_bao_cao(tmp_path / "problems", tmp_path / "x.md")
    assert not (tmp_path / "x.md").exists()


# ---------------------------------------------------------------------------------------------------------------- CLI

def test_cli_report_writes_the_file(verified_env, tmp_path, capsys):
    out = tmp_path / "out" / "BAO-CAO.md"
    assert cli.main(["--problems-root", str(verified_env.problems_root), "report", "--out", str(out)]) == 0
    text = capsys.readouterr()
    assert str(out) in text.out and "1 problems" in text.out and text.err == ""
    assert out.read_text(encoding="utf-8") == render(verified_env, tmp_path)


def test_cli_report_defaults_to_bank_bao_cao(verified_env, tmp_path, monkeypatch):
    from bank import paths

    monkeypatch.setattr(paths, "report_path", lambda: tmp_path / "default" / "BAO-CAO.md")
    assert cli.main(["--problems-root", str(verified_env.problems_root), "report"]) == 0
    assert (tmp_path / "default" / "BAO-CAO.md").is_file()


def test_default_paths():
    from bank import paths

    assert paths.report_path() == paths.AI_SERVICES / "bank" / "BAO-CAO.md" and paths.dist_dir() == paths.AI_SERVICES / "bank" / "dist"
