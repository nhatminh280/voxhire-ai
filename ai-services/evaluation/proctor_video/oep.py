"""Loader for the OEP dataset under `~/datasets/oep` (never copied, committed or printed beyond counts) and for hand-made
labels of own clips.

Layout (read from the real files, see fetch_oep.md): `subjectN/` holds
  - `gt.txt`: one line per cheating instance, `MMSS MMSS type`, separated by a tab or spaces, often with CRLF line ends.
    Times are minutes and seconds (two digits each) from the start of the webcam video. The type is a number; the paper's
    names for the numbers are not in READ_ME.txt, so this tool calls them "type N".
  - `<user>.wav`, `<user>1.avi` (the webcam above the monitor: the only video used) and `<user>2.avi` (the wearcam on the
    glasses: ignored).
  - A download in progress may show the avi as a smaller file, or as `OEP database/subjectN/<user>1.avi.zip`.
`files.txt` at the root lists every file with its size; a file is complete only at that size.
"""
import contextlib
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from evaluation.proctor_video.metrics import Interval

ACTORS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 17, 20, 21, 22, 23, 24)  # READ_ME.txt: 15 actors, they were told to cheat
REAL = (10, 11, 12, 13, 14, 15, 16, 18, 19)  # 9 real students; the proctor induced the cheats
_LINE = re.compile(r"^(\d{4})\s+(\d{4})\s+(\S+)$")


def subject_number(name: str) -> int:
    m = re.fullmatch(r"subject(\d+)", name)
    if not m:
        raise ValueError("not a subject folder")
    return int(m.group(1))


def group_of(n: int) -> str:
    """"actor" or "real"."""
    return "real" if n in REAL else "actor"


def _mmss(s: str) -> float:
    """"0135" -> 95.0. Seconds above 59 are not a time: ValueError."""
    if int(s[2:]) > 59:
        raise ValueError("seconds above 59")
    return int(s[:2]) * 60 + int(s[2:])


def parse_gt(text: str) -> tuple[list[Interval], int]:
    """`MMSS MMSS type` lines -> (intervals in seconds, number of bad lines). Blank lines are skipped, not counted."""
    out, bad = [], 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _LINE.match(line)
        try:
            a, b = (_mmss(m.group(1)), _mmss(m.group(2))) if m else (0.0, -1.0)
        except ValueError:
            a, b = 0.0, -1.0
        if b < a:
            bad += 1
            continue
        out.append((float(a), float(b), m.group(3)))
    return out, bad


def load_gt(subject_dir: Path) -> list[Interval]:
    return parse_gt((Path(subject_dir) / "gt.txt").read_text(errors="replace"))[0]


def _clock(s: str) -> float:
    """"90", "41.5", "1:05" or "1:05:00" (h:mm:ss only with two colons) -> seconds."""
    parts = [float(p) for p in s.split(":")]
    out = 0.0
    for p in parts:
        out = out * 60 + p
    return out


def load_labels(path: Path) -> list[Interval]:
    """Hand-written labels of an own clip: `START END label` per line, START/END in seconds or M:SS, `#` comments."""
    out = []
    for raw in Path(path).read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        a, b, *rest = line.split(None, 2)
        out.append((_clock(a), _clock(b), rest[0].strip() if rest else "cheat"))
    return out


def expected_sizes(root: Path) -> dict[str, int]:
    """`files.txt` -> {"subject1/Yousef1.avi": bytes}. Empty when the listing is missing."""
    f = Path(root) / "files.txt"
    if not f.is_file():
        return {}
    out = {}
    for line in f.read_text(errors="replace").splitlines():
        m = re.match(r"^OEP database/(.+?)\s+(\d+)\s+\d{4}-\d\d-\d\d", line)
        if m:
            out[m.group(1)] = int(m.group(2))
    return out


@dataclass(frozen=True)
class Webcam:
    kind: str  # "avi" or "zip"
    path: Path
    member: str | None  # the file inside the zip
    complete: bool


def _is_webcam(name: str) -> bool:
    return bool(re.search(r"1\.avi(\.zip)?$", name))  # the wearcam ends in 2.avi


def find_webcam(subject_dir: Path, sizes: dict[str, int]) -> Webcam | None:
    """The webcam file of a subject (`*1.avi`, or the same zipped), and whether it is complete.

    Complete = its size equals the listed size (an avi), or the archive opens, holds that avi and the avi's size is the
    listed one (a zip). With no listing, an avi is taken as complete and a zip when it opens."""
    d = Path(subject_dir)
    for f in sorted(d.rglob("*"), key=lambda f: (f.name.endswith(".zip"), str(f))):  # a plain avi before a zipped one
        if not f.is_file() or not _is_webcam(f.name):
            continue
        if f.name.endswith(".avi"):
            want = sizes.get(f"{d.name}/{f.name}")
            return Webcam("avi", f, None, want is None or f.stat().st_size == want)
        try:
            with zipfile.ZipFile(f) as z:
                member = next((i for i in z.infolist() if i.filename.endswith(".avi")), None)
        except (zipfile.BadZipFile, OSError):
            return Webcam("zip", f, None, False)
        if member is None:
            return Webcam("zip", f, None, False)
        want = sizes.get(f"{d.name}/{Path(member.filename).name}")
        return Webcam("zip", f, member.filename, want is None or member.file_size == want)
    return None


@contextlib.contextmanager
def open_webcam(w: Webcam, scratch: Path) -> Iterator[Path]:
    """The avi's path. A zipped one is unpacked into `scratch` for the duration and deleted afterwards."""
    if w.kind == "avi":
        yield w.path
        return
    scratch = Path(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    target = scratch / Path(w.member or "webcam.avi").name
    try:
        with zipfile.ZipFile(w.path) as z, z.open(w.member) as src, open(target, "wb") as dst:
            while chunk := src.read(1 << 20):
                dst.write(chunk)
        yield target
    finally:
        target.unlink(missing_ok=True)


def subject_dirs(root: Path, only: set[int] | None = None) -> list[Path]:
    """`subjectN` folders in numeric order, optionally only some numbers."""
    out = []
    for d in Path(root).iterdir():
        if d.is_dir() and re.fullmatch(r"subject\d+", d.name):
            if only is None or subject_number(d.name) in only:
                out.append(d)
    return sorted(out, key=lambda d: subject_number(d.name))
