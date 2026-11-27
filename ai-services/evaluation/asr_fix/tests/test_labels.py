"""labels.py: chọn tập con, nháp nhãn, kiểm nhãn, chia tune/test. Câu dưới đây do nhóm tự soạn."""
from labels import draft, pick_subset, split_of, validate
from manifests import ascii_candidates


def _rows(n: int, with_terms_every: int = 1) -> list[dict]:
    """n dòng giả; dòng i có chữ tiếng Anh nếu i chia hết `with_terms_every`."""
    out = []
    for i in range(n):
        text = f"em dùng docker số {i}" if i % with_terms_every == 0 else "em làm việc ở nhà"
        out.append({"id": f"row-{i:04d}", "text": text, "terms": [], "labelled": False})
    return out


def test_ascii_candidates_merge_runs():
    assert ascii_candidates("mô hình deep learning của em") == ["deep learning"]
    assert ascii_candidates("em bật chế độ snap to guide") == ["snap", "guide"]  # "to" giống âm tiết Việt: bị bỏ


def test_pick_subset_is_stable_and_capped():
    rows = _rows(200)
    ids = pick_subset(rows)
    assert len(ids) == 150 and ids == sorted(ids) and ids == pick_subset(rows)
    assert ids == pick_subset(list(reversed(rows)))  # không phụ thuộc thứ tự vào
    # dòng không có ứng viên ASCII bị loại; ít hơn n thì lấy hết
    mixed = _rows(60, with_terms_every=2)
    assert pick_subset(mixed) == sorted(r["id"] for r in mixed if r["text"].startswith("em dùng"))


def test_draft_uses_ascii_candidates_unchecked():
    rows = _rows(3)
    out = draft(["row-0001", "row-0000"], rows)
    assert out == [{"id": "row-0001", "terms": ["docker"], "checked": False},
                   {"id": "row-0000", "terms": ["docker"], "checked": False}]


def test_validate_flags_term_missing_from_reference():
    rows = [{"id": "a", "text": "em dùng Fast API và PostgreSQL"}]
    ok = [{"id": "a", "terms": ["FastAPI", "PostgreSQL"], "checked": True}]
    assert validate(ok, rows) == []
    missing = [{"id": "a", "terms": ["Kafka"], "checked": True}]
    assert len(validate(missing, rows)) == 1
    assert len(validate([{"id": "a", "terms": ["PostgreSQL"], "checked": False}], rows)) == 1
    assert len(validate([{"id": "zzz", "terms": [], "checked": True}], rows)) == 1  # id không có trong bộ


def test_split_is_deterministic_and_roughly_half():
    ids = [f"techtest-{100000 + 7 * i}" for i in range(508)]
    sides = [split_of(i) for i in ids]
    assert sides == [split_of(i) for i in ids] and set(sides) == {"tune", "test"}
    assert 0.4 <= sides.count("tune") / len(ids) <= 0.6
