"""The JD and CV files HR attached to a case: one file per kind, kept as uploaded so HR can open it again; the AI
reads the text the browser took out of it (cases.jd_text / cv_text), never the file.

Layout: cases/{cid}/{kind}/{name}, in the bucket when media_store is on, else under MEDIA_DIR. Nothing else records
the files (no table): the listing of that prefix is the record. With the bucket on, a bucket failure is a
StoreError for the caller (503), never a write to disk that the next listing would not see.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import unicodedata
from datetime import datetime, timezone

from . import config, media_store

KINDS = ("jd", "cv")
MAX_BYTES = 10 * 1024 * 1024  # frontend DOC_MAX_BYTES
TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain; charset=utf-8",
}
INLINE = (".pdf", ".txt")  # open in the browser tab; a docx downloads
NAME_MAX = 120
NAME_MAX_BYTES = 200  # filesystems allow 255 bytes per name; an accented letter takes 2-3


class FileRejected(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def clean_name(name: str) -> str:
    """The file's own name without any folder, control character or doubled space, at most NAME_MAX characters with
    its extension kept; "file" (+ extension) when nothing is left."""
    name = unicodedata.normalize("NFC", (name or "").replace("\\", "/").split("/")[-1])
    name = "".join(c for c in name if unicodedata.category(c)[0] != "C")
    name = re.sub(r"\s+", " ", name).strip()
    stem, ext = os.path.splitext(name)
    if not ext and stem.startswith(".") and stem.strip("."):  # ".pdf": all extension
        stem, ext = "", stem
    stem = stem.lstrip(". ")  # a dot-name is hidden on disk (and the upload's temp files start with ".up-")
    if not stem:
        stem = "file"
    ext = ext[:10]
    stem = stem[: NAME_MAX - len(ext)]
    room = NAME_MAX_BYTES - len(ext.encode())
    stem = stem.encode()[:room].decode("utf-8", "ignore")  # cut on a character boundary
    return (stem.rstrip() or "file") + ext


def check(name: str, data: bytes) -> str:
    """The content type to keep the file with; FileRejected("file_too_large" | "file_type") otherwise."""
    if len(data) > MAX_BYTES:
        raise FileRejected("file_too_large")
    ext = os.path.splitext(name)[1].lower()
    if ext not in TYPES:
        raise FileRejected("file_type")
    if ext == ".pdf" and not data.startswith(b"%PDF"):
        raise FileRejected("file_type")
    if ext == ".docx" and not data.startswith(b"PK\x03\x04"):
        raise FileRejected("file_type")
    if ext == ".txt":
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise FileRejected("file_type") from None
    return TYPES[ext]


def _prefix(cid: str, kind: str | None = None) -> str:
    return f"cases/{cid}/" + (f"{kind}/" if kind else "")


def _dir(cid: str, kind: str | None = None) -> str:
    return os.path.join(config.MEDIA_DIR, "cases", cid, *([kind] if kind else []))


def _iso(t: datetime) -> str:
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


def _entries(cid: str) -> dict[str, dict]:
    """kind -> {"name", "size", "uploaded_at", "key" | "path"} of the newest file of each kind."""
    found: dict[str, dict] = {}
    if media_store.enabled():
        for o in media_store.list_prefix(_prefix(cid)):
            parts = o["key"][len(_prefix(cid)):].split("/", 1)
            if len(parts) == 2 and parts[0] in KINDS and parts[1]:
                e = {"name": parts[1], "size": o["size"], "uploaded_at": _iso(o["modified"]), "key": o["key"]}
                if parts[0] not in found or e["uploaded_at"] >= found[parts[0]]["uploaded_at"]:
                    found[parts[0]] = e
        return found
    for kind in KINDS:
        d = _dir(cid, kind)
        if not os.path.isdir(d):
            continue
        for n in os.listdir(d):
            p = os.path.join(d, n)
            if n.startswith(".") or not os.path.isfile(p):
                continue
            st = os.stat(p)
            e = {"name": n, "size": st.st_size, "path": p,
                 "uploaded_at": _iso(datetime.fromtimestamp(st.st_mtime, timezone.utc))}
            if kind not in found or e["uploaded_at"] >= found[kind]["uploaded_at"]:
                found[kind] = e
    return found


def _public(e: dict | None) -> dict | None:
    return None if e is None else {k: e[k] for k in ("name", "size", "uploaded_at")}


def listing(cid: str) -> dict:
    found = _entries(cid)
    return {k: _public(found.get(k)) for k in KINDS}


def save(cid: str, kind: str, name: str, data: bytes) -> dict:
    """Keep data as the case's `kind` file (check() first), then drop the file it replaces."""
    name = clean_name(name)
    ctype = check(name, data)
    if media_store.enabled():
        key = _prefix(cid, kind) + name
        old = [o["key"] for o in media_store.list_prefix(_prefix(cid, kind)) if o["key"] != key]
        media_store.put_object(key, data, ctype)
        if old:
            media_store.delete_keys(old)
    else:
        d = _dir(cid, kind)
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".up-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, os.path.join(d, name))
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        for n in os.listdir(d):
            if n != name and not n.startswith(".up-"):
                os.remove(os.path.join(d, n))
    return _public(_entries(cid).get(kind))


def remove(cid: str, kind: str | None = None) -> None:
    """The case's `kind` file, or all its files; nothing there is no error."""
    if media_store.enabled():
        keys = [o["key"] for o in media_store.list_prefix(_prefix(cid, kind))]
        if keys:
            media_store.delete_keys(keys)
        return
    shutil.rmtree(_dir(cid, kind), ignore_errors=True)
    if kind and os.path.isdir(_dir(cid)) and not os.listdir(_dir(cid)):
        os.rmdir(_dir(cid))


def open_target(cid: str, kind: str) -> dict | None:
    """Where HR's link goes: {"url"} (a presigned GET) or {"path", "name", "ctype"} (the copy on disk); None if none."""
    e = _entries(cid).get(kind)
    if e is None:
        return None
    ext = os.path.splitext(e["name"])[1].lower()
    ctype = TYPES.get(ext, "application/octet-stream")
    if "key" in e:
        return {"url": media_store.object_url(e["key"], e["name"], ctype, ext in INLINE)}
    return {"path": e["path"], "name": e["name"], "ctype": ctype}
