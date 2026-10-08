import io

from docx import Document

from app.services import cv_extractor

SAMPLE_TXT = """Nguyen Van A
a.nguyen@example.com
+84 912 345 678

Summary
Backend engineer with 5 years experience.

Skills
Python, FastAPI, PostgreSQL; Docker | Kubernetes

Experience
Senior Backend Engineer at FooCorp (2021-2025)
Backend Engineer at BarCorp (2019-2021)

Education
BSc Computer Science, HCMUS
"""


def test_extract_txt_fields():
    cv = cv_extractor.extract_cv("cv.txt", SAMPLE_TXT.encode("utf-8"))
    assert cv.name == "Nguyen Van A"
    assert cv.email == "a.nguyen@example.com"
    assert cv.phone is not None and "912" in cv.phone
    assert "Python" in cv.skills
    assert "Kubernetes" in cv.skills  # split on , ; |
    assert any("FooCorp" in e for e in cv.experience)
    assert any("HCMUS" in e for e in cv.education)
    assert cv.summary and "Backend engineer" in cv.summary


def test_skills_are_split_on_multiple_delimiters():
    cv = cv_extractor.extract_cv("cv.txt", SAMPLE_TXT.encode("utf-8"))
    assert cv.skills == ["Python", "FastAPI", "PostgreSQL", "Docker", "Kubernetes"]


def test_extract_docx_fields():
    doc = Document()
    for line in ["Tran Thi B", "b.tran@example.com", "Skills", "Go, gRPC"]:
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)

    cv = cv_extractor.extract_cv("cv.docx", buf.getvalue())
    assert cv.email == "b.tran@example.com"
    assert "Go" in cv.skills and "gRPC" in cv.skills


def test_unknown_extension_falls_back_to_plain_text():
    cv = cv_extractor.extract_cv("cv.unknown", b"hi me@x.com")
    assert cv.email == "me@x.com"


def test_empty_cv_returns_empty_fields():
    cv = cv_extractor.extract_cv("cv.txt", b"")
    assert cv.email is None
    assert cv.skills == []
    assert cv.raw_text == ""


def test_pdf_dispatch(monkeypatch):
    called = {}

    def fake_read_pdf(data: bytes) -> str:
        called["hit"] = True
        return "x@y.com"

    monkeypatch.setattr(cv_extractor, "_read_pdf", fake_read_pdf)
    cv = cv_extractor.extract_cv("resume.PDF", b"%PDF-1.4 ...")
    assert called.get("hit") is True
    assert cv.email == "x@y.com"
