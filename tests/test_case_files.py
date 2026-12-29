"""JD / CV files of a case (case_files): one file per kind at cases/{cid}/{kind}/{name}, in the bucket when media_store
is on (a fake bucket here; tests/test_media_store_s3.py runs media_store against a real S3 server), else under
MEDIA_DIR. Run from the repo root:
    python -m pytest -q tests/test_case_files.py
"""
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import case_files, config, media_store  # noqa: E402

PDF = b"%PDF-1.7\n..."
DOCX = b"PK\x03\x04rest-of-zip"


@pytest.fixture
def disk(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "MEDIA_DIR", str(tmp_path))
    monkeypatch.setattr(media_store, "enabled", lambda: False)
    return tmp_path


class FakeBucket:
    def __init__(self):
        self.objects = {}  # key -> (bytes, ctype)
        self.fail = False
        self.urls = []

    def _check(self):
        if self.fail:
            raise media_store.StoreError("down")

    def put_object(self, key, data, ctype):
        self._check()
        self.objects[key] = (data, ctype)

    def list_prefix(self, prefix):
        self._check()
        at = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
        return [{"key": k, "size": len(v[0]), "modified": at} for k, v in sorted(self.objects.items())
                if k.startswith(prefix)]

    def delete_keys(self, keys):
        self._check()
        for k in keys:
            self.objects.pop(k, None)

    def object_url(self, key, filename, ctype, inline):
        self._check()
        self.urls.append((key, filename, ctype, inline))
        return f"https://bucket.test/{key}"


@pytest.fixture
def bucket(monkeypatch):
    b = FakeBucket()
    monkeypatch.setattr(media_store, "enabled", lambda: True)
    for name in ("put_object", "list_prefix", "delete_keys", "object_url"):
        monkeypatch.setattr(media_store, name, getattr(b, name))
    return b


def test_clean_name():
    assert case_files.clean_name("../a/Hồ sơ  CV.pdf") == "Hồ sơ CV.pdf"
    assert case_files.clean_name("C:\\Users\\me\\cv.docx") == "cv.docx"
    assert case_files.clean_name("a\x00b\x1f.txt") == "ab.txt"
    long = case_files.clean_name("x" * 300 + ".pdf")
    assert long.endswith(".pdf") and len(long) <= 120
    assert case_files.clean_name("") == "file"
    assert case_files.clean_name(".pdf") == "file.pdf"
    assert case_files.clean_name("..") == "file"


def test_check_accepts_and_rejects():
    assert case_files.check("a.pdf", PDF) == "application/pdf"
    assert case_files.check("a.DOCX", DOCX).startswith("application/vnd.openxmlformats")
    assert case_files.check("a.txt", "\ufeffxin chào".encode()).startswith("text/plain")
    for name, data, code in (("a.pdf", b"%PDF" + b"x" * case_files.MAX_BYTES, "file_too_large"),
                             ("a.doc", PDF, "file_type"), ("a.pdf", b"not a pdf", "file_type"),
                             ("a.docx", PDF, "file_type"), ("a.txt", b"\xff\xfe\x00", "file_type"),
                             ("noext", PDF, "file_type")):
        with pytest.raises(case_files.FileRejected) as e:
            case_files.check(name, data)
        assert e.value.code == code, name


def test_disk_save_list_replace_remove(disk):
    cid = "c1"
    assert case_files.listing(cid) == {"jd": None, "cv": None}
    saved = case_files.save(cid, "cv", "a.pdf", PDF)
    assert saved["name"] == "a.pdf" and saved["size"] == len(PDF) and saved["uploaded_at"]
    got = case_files.listing(cid)
    assert got["jd"] is None and got["cv"]["name"] == "a.pdf"

    case_files.save(cid, "cv", "b.pdf", PDF + b"2")
    assert case_files.listing(cid)["cv"]["name"] == "b.pdf"
    assert os.listdir(disk / "cases" / cid / "cv") == ["b.pdf"]
    t = case_files.open_target(cid, "cv")
    assert t["name"] == "b.pdf" and t["ctype"] == "application/pdf" and Path(t["path"]).read_bytes() == PDF + b"2"

    case_files.save(cid, "jd", "jd.txt", b"JD text")
    case_files.remove(cid, "cv")
    got = case_files.listing(cid)
    assert got["cv"] is None and got["jd"]["name"] == "jd.txt"
    assert case_files.open_target(cid, "cv") is None
    case_files.remove(cid)
    assert case_files.listing(cid) == {"jd": None, "cv": None}
    assert not (disk / "cases" / cid).exists()
    case_files.remove(cid)  # nothing left: no error


def test_bucket_save_list_replace_remove(bucket):
    cid = "c2"
    case_files.save(cid, "cv", "Hồ sơ.pdf", PDF)
    assert list(bucket.objects) == [f"cases/{cid}/cv/Hồ sơ.pdf"]
    assert bucket.objects[f"cases/{cid}/cv/Hồ sơ.pdf"][1] == "application/pdf"
    case_files.save(cid, "cv", "new.docx", DOCX)
    assert list(bucket.objects) == [f"cases/{cid}/cv/new.docx"]
    got = case_files.listing(cid)
    assert got["cv"] == {"name": "new.docx", "size": len(DOCX), "uploaded_at": "2026-12-18T09:00:00+00:00"}

    assert case_files.open_target(cid, "cv") == {"url": f"https://bucket.test/cases/{cid}/cv/new.docx"}
    assert bucket.urls[-1][3] is False  # a docx downloads
    case_files.save(cid, "jd", "jd.pdf", PDF)
    case_files.open_target(cid, "jd")
    assert bucket.urls[-1][1:] == ("jd.pdf", "application/pdf", True)  # a pdf opens in the tab

    case_files.remove(cid, "cv")
    assert list(bucket.objects) == [f"cases/{cid}/jd/jd.pdf"]
    case_files.remove(cid)
    assert bucket.objects == {}


def test_other_cases_are_not_touched(bucket):
    case_files.save("c3", "cv", "a.pdf", PDF)
    case_files.save("c30", "cv", "b.pdf", PDF)
    case_files.remove("c3")
    assert list(bucket.objects) == ["cases/c30/cv/b.pdf"]


def test_bucket_error_is_store_error(bucket):
    bucket.fail = True
    with pytest.raises(media_store.StoreError):
        case_files.listing("c4")
    with pytest.raises(media_store.StoreError):
        case_files.save("c4", "cv", "a.pdf", PDF)


def test_content_disposition_keeps_the_real_name():
    h = media_store.content_disposition('Hồ sơ "A".pdf', True)
    assert h.startswith('inline; filename="H') and '"A"' not in h
    assert "filename*=UTF-8''H%E1%BB%93%20s%C6%A1%20%22A%22.pdf" in h
    assert media_store.content_disposition("cv.docx", False).startswith('attachment; filename="cv.docx"')


def test_a_leading_dot_is_dropped_so_the_file_is_listed(disk):
    assert case_files.clean_name(".cv.pdf") == "cv.pdf"
    assert case_files.clean_name("...hidden.txt") == "hidden.txt"
    case_files.save("c5", "cv", "old.pdf", PDF)
    assert case_files.save("c5", "cv", ".cv.pdf", PDF)["name"] == "cv.pdf"
    assert case_files.listing("c5")["cv"]["name"] == "cv.pdf"


def test_a_long_accented_name_fits_the_filesystem(disk):
    name = case_files.clean_name("ệ" * 120 + ".pdf")
    assert name.endswith(".pdf") and len(name.encode()) <= case_files.NAME_MAX_BYTES
    name.encode().decode()  # cut on a character boundary
    assert case_files.save("c6", "cv", "ệ" * 120 + ".pdf", PDF)["name"] == name


def test_a_failed_disk_write_leaves_no_temp_file(disk, monkeypatch):
    def boom(*a):
        raise OSError("disk full")
    monkeypatch.setattr(case_files.os, "replace", boom)
    with pytest.raises(OSError):
        case_files.save("c7", "cv", "a.pdf", PDF)
    assert os.listdir(disk / "cases" / "c7" / "cv") == []
