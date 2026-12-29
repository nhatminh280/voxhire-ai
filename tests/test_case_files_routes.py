"""HR routes for a case's JD / CV files: attach (PUT), list (GET, with a media-token link), open the link, remove
(DELETE); refused files, a bucket that is down, the activity log. Files on disk under MEDIA_DIR (the env fixture);
case_files itself is tested in tests/test_case_files.py. Run from the repo root:
    python -m pytest -q tests/test_case_files_routes.py
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server_proctor import env  # noqa: E402,F401
from test_recording_limits import client  # noqa: E402,F401
from backend.app import case_files, media_store, security  # noqa: E402
from backend.app.entities import Activity, Candidate, Case, User  # noqa: E402

PDF = b"%PDF-1.7\nhello"


@pytest.fixture
def hr(env):  # noqa: F811
    with env.db_session() as d:
        u = User(email="hr@example.com", password_hash="h")
        d.add(u)
        cand = Candidate(full_name="Lan")
        d.add(cand)
        d.flush()
        c = Case(candidate_id=cand.id, candidate_name="Lan", position="Backend")
        d.add(c)
        d.flush()
        return c.id, {"Authorization": f"Bearer {security.hr_token(u.id, 'h')}"}


def _put(client, cid, h, kind="cv", name="Hồ sơ Lan.pdf", data=PDF):  # noqa: F811
    return client.put(f"/api/cases/{cid}/files/{kind}", headers=h, files={"file": (name, data, "application/pdf")})


def test_upload_list_open_remove(env, client, hr):  # noqa: F811
    cid, h = hr
    r = _put(client, cid, h)
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Hồ sơ Lan.pdf" and r.json()["size"] == len(PDF)

    got = client.get(f"/api/cases/{cid}/files", headers=h).json()
    assert got["jd"] is None and got["cv"]["name"] == "Hồ sơ Lan.pdf"
    url = got["cv"]["url"]
    assert url.startswith(f"/api/media/case-files/{cid}/cv?token=")
    f = client.get(url)  # a plain link: no HR header
    assert f.status_code == 200 and f.content == PDF
    assert f.headers["content-type"] == "application/pdf"
    assert f.headers["content-disposition"].startswith("inline;") and "filename*=UTF-8''H%E1%BB%93" in f.headers["content-disposition"]

    assert client.delete(f"/api/cases/{cid}/files/cv", headers=h).json() == {"removed": "cv"}
    assert client.get(f"/api/cases/{cid}/files", headers=h).json() == {"jd": None, "cv": None}
    assert client.get(url).status_code == 404
    with env.db_session() as d:
        rows = d.scalars(select(Activity).where(Activity.case_id == cid).order_by(Activity.at)).all()
        kinds = [(a.action, a.detail.get("kind"), a.detail.get("name")) for a in rows]
    assert kinds == [("case_file_added", "cv", "Hồ sơ Lan.pdf"), ("case_file_removed", "cv", "Hồ sơ Lan.pdf")]


def test_rejections(client, hr):  # noqa: F811
    cid, h = hr
    assert _put(client, cid, h, kind="photo").json()["detail"] == "not_found"
    assert _put(client, "nope", h).status_code == 404
    r = _put(client, cid, h, name="cv.doc")
    assert (r.status_code, r.json()["detail"]) == (415, "file_type")
    r = _put(client, cid, h, data=b"%PDF" + b"x" * case_files.MAX_BYTES)
    assert (r.status_code, r.json()["detail"]) == (413, "file_too_large")
    assert client.put(f"/api/cases/{cid}/files/cv", files={"file": ("a.pdf", PDF)}).status_code == 401
    assert client.get(f"/api/cases/{cid}/files").status_code == 401
    assert client.delete(f"/api/cases/{cid}/files/cv").status_code == 401


def test_media_link_token(client, hr):  # noqa: F811
    cid, h = hr
    _put(client, cid, h)
    assert client.get(f"/api/media/case-files/{cid}/cv?token={security.media_token('doc', f'{cid}/jd')}").status_code == 403
    assert client.get(f"/api/media/case-files/{cid}/cv?token={security.media_token('rec', f'{cid}/cv')}").status_code == 403
    assert client.get(f"/api/media/case-files/{cid}/cv").status_code == 422  # no token at all


def test_bucket_link_redirects(monkeypatch, client, hr):  # noqa: F811
    cid, h = hr
    monkeypatch.setattr(case_files, "open_target", lambda c, k: {"url": "https://bucket.test/x"})
    r = client.get(f"/api/media/case-files/{cid}/cv?token={security.media_token('doc', f'{cid}/cv')}",
                   follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "https://bucket.test/x"


def test_bucket_down(monkeypatch, client, hr):  # noqa: F811
    cid, h = hr

    def down(*a, **k):
        raise media_store.StoreError("down")
    for name in ("listing", "save", "remove", "open_target"):
        monkeypatch.setattr(case_files, name, down)
    for r in (client.get(f"/api/cases/{cid}/files", headers=h), _put(client, cid, h),
              client.delete(f"/api/cases/{cid}/files/cv", headers=h),
              client.get(f"/api/media/case-files/{cid}/cv?token={security.media_token('doc', f'{cid}/cv')}")):
        assert (r.status_code, r.json()["detail"]) == (503, "files_unavailable")
