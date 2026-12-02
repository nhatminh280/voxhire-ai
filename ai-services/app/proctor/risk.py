"""Proctor risk brain: rules R1-R7 over the integrity events of one phase, as a pure function.

`assess(req)` reads only what the request carries (no I/O, no clock: the times are in the request) and returns a level
(low / medium / high / insufficient), 1-5 short reasons, the findings (each pointing at the events that make it) and the
coverage (which detectors ran). Wording comes from fixed templates, never from an LLM. It never changes a score or a
recommendation: HR decides.

Which events count (same set as the integrity counts, so HR sees one number): `counted`, not dismissed by HR, not `stale`,
no `duplicate_of`. "Listed only" kinds (`face_absent`, `speech_during_oa`, `video_frozen`, `other_voice`, `gaze_down`, and
every gaze kind in phase 2) never make a finding. Design: docs/orchestrator/thiet-ke-proctor-1-bo-nao.md (section
"Cập nhật 29/11" wins). Every threshold is a named constant; those marked "(Claude chọn)" are not fixed by the spec's text.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass

from app.proctor.risk_models import Coverage, Finding, RiskEvent, RiskRequest, RiskResult

logger = logging.getLogger(__name__)

# R1: strong signals on their own
# (user 30/11) the invitation asks the candidate to sit alone, so ONE counted episode is high in every phase; pictures /
# posters are still dropped once the server checked the video (`server_static`, `server_check`). Was: 5 s -> medium, 3 -> high
MULTI_FACE_HIGH_COUNT = 1
# (user 01/12) ... but only an episode of at least this long is high; shorter ones (someone walking past, a 2 s browser
# flicker) are medium. An episode the server saw (its own rule needs 5 s) or HR confirmed is high whatever its length.
MULTI_FACE_HIGH_S = 3.0
# (user 01/12) a second screen plugged in is like a tab switch: ONE counted episode is high in every phase
SECOND_SCREEN_HIGH_COUNT = 1
PHONE_MEDIUM_COUNT = 1  # (Claude chọn) a counted phone_detected (3 of 3 detector runs, about 3 s) -> medium
PHONE_HIGH_COUNT = 2  # (user 29/11) this many phones within BURST_WINDOW_S of each other -> high; scattered ones stay medium
# R2: bursts of one kind inside a sliding window
BURST_WINDOW_S = 300.0  # 5 minutes
TAB_SWITCH_MEDIUM, TAB_SWITCH_HIGH = 3, 6  # phase 2 only (a burst in a 5-minute window)
# (user 30/11) no company lets a candidate look things up: in phases 1 and 3 ONE counted tab switch is high
STRICT_TAB_PHASES = ("oa", "interview")
GAZE_MEDIUM, GAZE_HIGH = 4, 8
# R3: combinations (gap = from the end of the first event to the start of the second)
TAB_THEN_PASTE_S = 60.0
DEVICE_THEN_FACE_OR_GAZE_S = 60.0
COPY_THEN_TAB_S = 30.0
# (user 29/11) R3 tab-then-paste and R4a waited at "medium" until the FE tagged the editor's own pastes
# (details.internal); the FE does since #34 (main 2feac1a), so they are "high" again (user 01/12).
# Internal pastes are left out of both rules.
PASTE_LEVEL = "high"
# R4: share of a task / station frame taken up by tab switches or looking away
CONTEXT_SHARE = 0.30
CONTEXT_MIN_FRAME_S = 60.0  # (Claude chọn) a frame shorter than this says nothing (two glances in a 20 s task)
# R5: total looking away
GAZE_TOTAL_SHARE = 0.15  # over this share of the session -> medium
# R6: missing video
RECORDING_GAP_S = 60.0  # more than this much video missing, against the length of the session
# R7: tab switch while answering (phase 2); a window without an end runs to the end of the session
ANSWER_TAB_MEDIUM_QUESTIONS = 1  # (Claude chọn)
ANSWER_TAB_HIGH_QUESTIONS = 2  # (Claude chọn)

# Detectors the level cannot go without (missing -> coverage incomplete -> never "low"), (Claude chọn). Others are listed only.
# "face" is missing unless the server checked the video (`server_checked`) or the browser detector ran; "focus" (tab switches)
# unless the browser proctor ran (see `_browser_ran`); "recording" when there are no parts.
REQUIRED = ("face", "focus", "recording")
SERVER_VIDEO = "server_video"
UNKNOWN_DETECTOR = "?"  # the backend's name for an unsupported event with no detector: not shown to HR
# gaze kinds read per phase: nothing in phase 2 (the looking kinds are listed only there); sustained looking down only in phase 3
GAZE_KINDS = {"oa": ("gaze_away",), "screening": (), "interview": ("gaze_away", "gaze_down_sustained")}
_COPY_KEYS = ("copy", "cut")
_RANK = {"medium": 1, "high": 2}
LIVE_ALERT_PHASES = ("oa", "interview")  # (user 30/11) phases 1 and 3 alert HR live; phase 2 never does
# (Claude chọn) the device snapshot that marks a new browser run is posted only after enumerateDevices() resolves, so an
# episode can start a moment BEFORE its own run's marker; only one older than this is from a previous run (lost its end)
RUN_MARKER_SLACK_S = 10.0
MAX_REASONS = 5

_T = {
    "vi": {
        "confirmed": " (HR đã xác nhận)",
        "faces_unverified": " (có thể là ảnh/poster phía sau, server chưa kiểm video)",
        "r1_faces": "Có nhiều khuôn mặt trong khung hình {n} lần, tổng {s} giây.",
        "r2_tab": "Chuyển tab {n} lần, tổng {s} giây ở ngoài bài.",
        "live_faces": " Đang có nhiều khuôn mặt ({s} giây).",
        "live_tab": " Đang ở tab khác ({s} giây).",
        "r1_screen": "Có màn hình phụ {n} lần, tổng {s} giây.",
        "live_screen": " Đang có màn hình phụ ({s} giây).",
        "r1_phone": "Thấy điện thoại {n} lần.",
        "r1_phone_burst": "Thấy điện thoại {n} lần trong vòng {m} phút.",
        "r2": "{label}: {n} lần trong vòng {m} phút.",
        "r3_paste": "Chuyển tab rồi dán nội dung lớn trong vòng {s} giây ({n} lần).",
        "r3_device": "Đổi mic / camera rồi có nhiều khuôn mặt hoặc nhìn ra ngoài trong vòng {s} giây ({n} lần).",
        "r3_copy": "Sao chép hoặc cắt rồi chuyển tab trong vòng {s} giây ({n} lần).",
        "r4": "{what}: chuyển tab hoặc nhìn ra ngoài chiếm {p}% thời gian.",
        "r4_task": "bài {id}",
        "r4_exam": "Bài thi",
        "r4_station": "{kind}",
        "station_kinds": {"coding": "Phần bài code", "qa": "Phần hỏi đáp"},
        "station_n": "Phần {i}",
        "r4a": "Dán nội dung lớn vào bài code đã qua hết test ({n} lần).",
        "r5": "Nhìn ra ngoài màn hình tổng cộng {p}% thời gian buổi.",
        "r6": "Không có hình đoạn {a}-{b} (thiếu {s} giây).",
        "r6_more": " Và {n} đoạn khác.",
        "r7": "Chuyển tab trong lúc trả lời {n} câu hỏi.",
        "label_tab": "Chuyển tab",
        "label_gaze": "Nhìn ra ngoài màn hình",
        "label_down": "Cúi nhìn xuống lâu",
        "none": "Không có dấu hiệu đáng chú ý trong các bộ dò đã chạy.",
        "insufficient": "Chưa đủ dữ liệu: chưa kiểm được {names}.",
        "more": "Và {n} phát hiện khác.",
        "level": {"low": "thấp", "medium": "vừa", "high": "cao", "insufficient": "chưa đủ dữ liệu"},
        "note_level": "Mức rủi ro: {l}.",
        "note_cov": "Chưa kiểm được: {names}.",
        "note_prov": "Server đang kiểm video, kết quả này là tạm thời.",
        "note_end": "Chỉ để HR xem lại; hệ thống không kết luận gian lận.",
        "cov": {"face": "dò mặt / hướng nhìn", "focus": "chuyển tab", "recording": "ghi hình", "server_video": "server kiểm video",
                "server_audio": "server kiểm âm thanh", "server_voice": "server dò giọng", "server_voice_enrol": "server học giọng ứng viên", "usb": "thiết bị USB",
                "window_management": "màn hình phụ"},
    },
    "en": {
        "confirmed": " (confirmed by HR)",
        "faces_unverified": " (may be a picture or poster behind the candidate; the server has not checked the video)",
        "r1_faces": "Episodes with more than one face in the frame: {n}, {s} seconds in total.",
        "r2_tab": "Tab switches: {n}, {s} seconds away in total.",
        "live_faces": " More than one face right now ({s} seconds).",
        "live_tab": " In another tab right now ({s} seconds).",
        "r1_screen": "Second screen connected: {n} time(s), {s} seconds in total.",
        "live_screen": " A second screen is connected right now ({s} seconds).",
        "r1_phone": "A phone was seen {n} time(s).",
        "r1_phone_burst": "A phone was seen {n} times within {m} minutes.",
        "r2": "{label}: {n} times within {m} minutes.",
        "r3_paste": "Tab switch followed by a large paste within {s} seconds ({n} time(s)).",
        "r3_device": "Mic / camera change followed by extra faces or looking away within {s} seconds ({n} time(s)).",
        "r3_copy": "Copy or cut followed by a tab switch within {s} seconds ({n} time(s)).",
        "r4": "{what}: tab switches or looking away took {p}% of the time.",
        "r4_task": "task {id}",
        "r4_exam": "The exam",
        "r4_station": "{kind}",
        "station_kinds": {"coding": "Coding part", "qa": "Q&A part"},
        "station_n": "Part {i}",
        "r4a": "Large paste into a coding task that passed all tests ({n} time(s)).",
        "r5": "Looked away from the screen for {p}% of the session in total.",
        "r6": "No video from {a} to {b} ({s} seconds missing).",
        "r6_more": " And {n} more gap(s).",
        "r7": "Tab switches while answering {n} question(s).",
        "label_tab": "Tab switches",
        "label_gaze": "Looking away from the screen",
        "label_down": "Looking down for a long time",
        "none": "Nothing notable in the detectors that ran.",
        "insufficient": "Insufficient data: could not check {names}.",
        "more": "And {n} more finding(s).",
        "level": {"low": "low", "medium": "medium", "high": "high", "insufficient": "insufficient data"},
        "note_level": "Risk level: {l}.",
        "note_cov": "Not checked: {names}.",
        "note_prov": "The server is still checking the video; this result is provisional.",
        "note_end": "For HR to review; the system does not conclude cheating.",
        "cov": {"face": "face / gaze detection", "focus": "tab switching", "recording": "recording", "server_video": "server video check",
                "server_audio": "server audio check", "server_voice": "server voice check", "server_voice_enrol": "server voice enrolment", "usb": "USB devices",
                "window_management": "second screen"},
    },
}


@dataclass(frozen=True)
class _Ev:
    """An event the rules may use: epoch start / end (end >= start) and the HR confirmation."""

    id: str
    kind: str
    start: float
    end: float
    confirmed: bool
    key: str
    seen: bool  # from the server, or a browser event the server saw (details.server_check == "seen")
    internal: bool  # a paste of text copied inside the editor
    inventory: bool  # the device snapshot at the start of a browser run
    open: bool = False  # no end yet (a call made during the phase): it runs to the request's `ended_at`


def _from_server(e: RiskEvent) -> bool:
    return e.source == "server" or (e.details or {}).get("source") == "server"


def _usable(e: RiskEvent) -> bool:
    d = e.details or {}
    if not (e.counted and e.review_status != "dismissed" and not d.get("stale") and not d.get("duplicate_of")):
        return False
    if not _from_server(e):  # the server's verdict on a browser event (user 29/11): a picture, or nothing there
        if e.kind == "multiple_faces" and d.get("server_static"):
            return False
        if e.kind in ("gaze_away", "multiple_faces") and d.get("server_check") == "not_seen":
            return False
    return True


def _norm(e: RiskEvent) -> _Ev:
    d = e.details or {}
    end = e.ended_at if e.ended_at is not None and e.ended_at >= e.started_at else e.started_at
    return _Ev(e.id, e.kind, e.started_at, end, e.review_status == "confirmed", str(d.get("key") or ""),
               _from_server(e) or d.get("server_check") == "seen", bool(d.get("internal")), bool(d.get("inventory")),
               e.ended_at is None)


def _union_s(intervals: list[tuple[float, float]]) -> float:
    """Total length of the union of ``(start, end)`` intervals."""
    total, cur_s, cur_e = 0.0, None, None
    for s, e in sorted(intervals):
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    return total + (cur_e - cur_s if cur_e is not None else 0.0)


def _clock(seconds: float) -> str:
    """``m:ss`` (``h:mm:ss`` from one hour), rounded down."""
    s = max(0, math.floor(seconds))
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _pct(x: float) -> int:
    return int(round(x * 100))


def _best_window(evs: list[_Ev]) -> list[_Ev]:
    """The most events of one kind that start within ``BURST_WINDOW_S`` of each other (the earliest on a tie)."""
    best: list[_Ev] = []
    lo = 0
    for hi in range(len(evs)):
        while evs[hi].start - evs[lo].start > BURST_WINDOW_S:
            lo += 1
        if hi - lo + 1 > len(best):
            best = evs[lo:hi + 1]
    return best


def _level_by_count(n: int, medium: int, high: int) -> str | None:
    return "high" if n >= high else "medium" if n >= medium else None


class _Brain:
    def __init__(self, req: RiskRequest):
        self.req = req
        self.t = _T[req.language]
        self.dur = max(req.ended_at - req.started_at, 0.0)
        self.evs = [_norm(e) for e in sorted(req.events, key=lambda x: (x.started_at, x.id)) if _usable(e)]
        # every browser run starts with a marker (see `_browser_ran`): an event still open from before the latest one lost
        # its end when the page reloaded
        self.run_start = max((e.started_at for e in req.events if _is_run_marker(e)), default=None)
        self.findings: list[Finding] = []
        self.unverified: set[int] = set()  # id() of findings that only browser faces make (live: maybe a poster)
        self.live: dict[int, str] = {}  # id() of a finding -> "still going on" text, for the live alert only

    # -- helpers
    def of(self, *kinds: str) -> list[_Ev]:
        return [e for e in self.evs if e.kind in kinds]

    def gaze_away(self) -> list[_Ev]:
        return self.of("gaze_away") if "gaze_away" in GAZE_KINDS[self.req.phase] else []

    def _running(self, kind: str) -> _Ev | None:
        """The event of `kind` still going on, or None. Only during the phase (`live`): after it an open event lost its end.
        It must be the LATEST event of its kind among ALL events (a later one, even one HR dismissed or the server dropped,
        means the open one lost its end), usable, open, and started in the current browser run (not before the latest
        start-of-run marker: the page reloaded while it was open)."""
        if not self.req.live:
            return None
        raw = [e for e in self.req.events if e.kind == kind]
        last = max(raw, key=lambda e: (e.started_at, e.id), default=None)
        if last is None or last.ended_at is not None or not _usable(last):
            return None
        if self.run_start is not None and last.started_at < self.run_start - RUN_MARKER_SLACK_S:
            return None
        return next((e for e in self.evs if e.id == last.id), None)

    def total_s(self, evs: list[_Ev], kind: str) -> float:
        """Time covered by the events of `kind`; the running one runs to `ended_at` ("now"), any other open one is 0 s."""
        run = self._running(kind)
        return _union_s([(e.start, max(e.start, self.req.ended_at) if e is run else e.end) for e in evs])

    def length_s(self, e: _Ev, kind: str) -> float:
        """How long one event of `kind` lasted: the running one to `ended_at` ("now"), any other open one 0 s (as in
        `total_s`: it lost its end)."""
        return max(0.0, self.req.ended_at - e.start) if e is self._running(kind) else e.end - e.start

    def ongoing_s(self, kind: str) -> float:
        """How long the running event of `kind` has been going on (0 when none is)."""
        run = self._running(kind)
        return max(0.0, self.req.ended_at - run.start) if run is not None else 0.0

    def screen_periods(self, screens: list[_Ev]) -> list[tuple[float, float]]:
        """Time periods with a second screen. Unlike a glance, a screen stays plugged in, so an episode that lost its end
        (tab closed, browser died, page reloaded) is not 0 s: it runs until the next browser run started (a start-of-run
        marker after its own run's, which comes up to RUN_MARKER_SLACK_S after it), the next second-screen event, or the end
        of the phase, whichever comes first. The running one runs to "now". Periods at most RUN_MARKER_SLACK_S apart are one:
        a reload re-opens the same screen."""
        run = self._running("secondary_monitor")
        cuts = sorted([e.started_at for e in self.req.events if _is_run_marker(e)]
                      + [e.started_at for e in self.req.events if e.kind == "secondary_monitor"])
        intervals = []
        for e in screens:
            if e is run:
                end = self.req.ended_at
            elif e.open:
                later = [c for c in cuts if c > e.start + RUN_MARKER_SLACK_S] + [self.req.ended_at]
                end = min(later)
            else:
                end = e.end
            intervals.append((e.start, max(e.start, end)))
        periods: list[tuple[float, float]] = []
        for a, b in sorted(intervals):
            if periods and a <= periods[-1][1] + RUN_MARKER_SLACK_S:
                periods[-1] = (periods[-1][0], max(periods[-1][1], b))
            else:
                periods.append((a, b))
        return periods

    def add(self, rule: str, level: str, text: str, events: list[_Ev], t: float | None = None) -> None:
        events = sorted({e.id: e for e in events}.values(), key=lambda e: (e.start, e.id))
        if any(e.confirmed for e in events):
            text += self.t["confirmed"]
        first = t if t is not None else (events[0].start if events else self.req.started_at)
        self.findings.append(Finding(rule=rule, level=level, text=text, event_ids=[e.id for e in events], t=first))

    # -- rules
    def r1(self) -> None:
        faces = self.of("multiple_faces")
        long_ = [e for e in faces if e.seen or e.confirmed or self.length_s(e, "multiple_faces") >= MULTI_FACE_HIGH_S]
        if faces and len(faces) >= MULTI_FACE_HIGH_COUNT:
            level = "high" if long_ else "medium"
            self.add("R1", level, self.t["r1_faces"].format(n=len(faces), s=round(self.total_s(faces, "multiple_faces"))),
                     faces)
            # "maybe a poster": no face the server saw, the server has not checked, and HR has not confirmed any
            if not any(e.seen or e.confirmed for e in faces) and not _server_checked(self.req):
                self.unverified.add(id(self.findings[-1]))
            if self.ongoing_s("multiple_faces") > 0:
                self.live[id(self.findings[-1])] = self.t["live_faces"].format(s=round(self.ongoing_s("multiple_faces")))
        screens = self.of("secondary_monitor")
        if len(screens) >= SECOND_SCREEN_HIGH_COUNT:
            periods = self.screen_periods(screens)
            s = round(sum(b - a for a, b in periods))
            self.add("R1", "high", self.t["r1_screen"].format(n=len(periods), s=s), screens)
            last = periods[-1]
            if self._running("secondary_monitor") is not None and last[1] > last[0]:  # the last period runs to "now"
                self.live[id(self.findings[-1])] = self.t["live_screen"].format(s=round(last[1] - last[0]))
        phones = self.of("phone_detected")
        burst = _best_window(phones)
        if len(burst) >= PHONE_HIGH_COUNT:
            text = self.t["r1_phone_burst"].format(n=len(burst), m=round(BURST_WINDOW_S / 60))
            self.add("R1", "high", text, burst)
        elif len(phones) >= PHONE_MEDIUM_COUNT:
            self.add("R1", "medium", self.t["r1_phone"].format(n=len(phones)), phones)

    def burst(self, evs: list[_Ev], medium: int, high: int, label: str, strong: list[_Ev] | None = None) -> None:
        """One kind per burst. ``strong`` (default: all) are the events that may carry the level to high: browser-only
        gaze reaches medium at most (user 29/11), because the browser cannot tell looking down at the keyboard from looking
        away."""
        best = _best_window(evs)
        best_strong = _best_window(evs if strong is None else strong)
        if len(best_strong) >= high:
            level, shown = "high", best_strong
        elif len(best) >= medium:
            level, shown = "medium", best
        else:
            return
        self.add("R2", level, self.t["r2"].format(label=label, n=len(shown), m=round(BURST_WINDOW_S / 60)), shown)

    def r2(self) -> None:
        tabs = self.of("tab_switch")
        if self.req.phase in STRICT_TAB_PHASES:
            if tabs:
                self.add("R2", "high", self.t["r2_tab"].format(n=len(tabs), s=round(self.total_s(tabs, "tab_switch"))), tabs)
                if self.ongoing_s("tab_switch") > 0:
                    self.live[id(self.findings[-1])] = self.t["live_tab"].format(s=round(self.ongoing_s("tab_switch")))
        else:
            self.burst(tabs, TAB_SWITCH_MEDIUM, TAB_SWITCH_HIGH, self.t["label_tab"])
        # one kind per burst: looking away and looking down are never added together
        away = self.gaze_away()
        self.burst(away, GAZE_MEDIUM, GAZE_HIGH, self.t["label_gaze"], strong=[e for e in away if e.seen])
        if "gaze_down_sustained" in GAZE_KINDS[self.req.phase]:
            self.burst(self.of("gaze_down_sustained"), GAZE_MEDIUM, GAZE_HIGH, self.t["label_down"])

    def r3(self) -> None:
        tabs = self.of("tab_switch")
        pastes = [p for p in self.of("paste_large") if not p.internal]
        pairs = _pairs(tabs, pastes, TAB_THEN_PASTE_S)
        if pairs:
            self.add("R3", PASTE_LEVEL, self.t["r3_paste"].format(s=round(TAB_THEN_PASTE_S), n=_second_count(pairs)), _flat(pairs))
        changes = [e for e in self.of("device_change") if not e.inventory]
        pairs = _pairs(changes, self.of("multiple_faces") + self.gaze_away(), DEVICE_THEN_FACE_OR_GAZE_S)
        if pairs:
            self.add("R3", "medium", self.t["r3_device"].format(s=round(DEVICE_THEN_FACE_OR_GAZE_S), n=_second_count(pairs)),
                     _flat(pairs))
        copies = [e for e in self.evs if e.kind in _COPY_KEYS or (e.kind != "paste_large" and e.key in _COPY_KEYS)]
        pairs = _pairs(copies, tabs, COPY_THEN_TAB_S)
        if pairs:
            self.add("R3", "medium", self.t["r3_copy"].format(s=round(COPY_THEN_TAB_S), n=_second_count(pairs)), _flat(pairs))

    def frames(self) -> list[tuple[str, list[tuple[float, float]]]]:
        """(label, time frames) the share rule R4 looks at; none in phase 2."""
        req, t = self.req, self.t
        if req.phase == "screening":
            return []
        if req.phase == "interview":
            return [(t["r4_station"].format(kind=t["station_kinds"].get(s.kind) or t["station_n"].format(i=i + 1)), [(s.t0, s.t1)])
                    for i, s in enumerate(req.stations)]
        if not req.focus:
            return [(t["r4_exam"], [(req.started_at, req.ended_at)])]
        return [(t["r4_task"].format(id=task), frs) for task, frs in self.task_frames().items()]

    def task_frames(self) -> dict[str, list[tuple[float, float]]]:
        """OA: the time frames of each task, from the focus marks (a frame runs to the next mark or the end of the exam)."""
        req = self.req
        marks = sorted(req.focus, key=lambda m: m.at)
        by_task: dict[str, list[tuple[float, float]]] = {}
        for i, m in enumerate(marks):
            end = marks[i + 1].at if i + 1 < len(marks) else req.ended_at
            by_task.setdefault(m.task_id, []).append((max(m.at, req.started_at), min(end, req.ended_at)))
        return by_task

    def r4a(self) -> None:
        """A counted large paste while on a task whose tests all passed (OA; needs focus marks to place the paste)."""
        req = self.req
        if req.phase != "oa" or not req.focus:
            return
        passed = {r.task_id for r in req.task_results if r.all_passed}
        frames = self.task_frames()
        hits = [p for p in self.of("paste_large")
                if not p.internal and any(a <= p.start <= b for task in passed for a, b in frames.get(task, []))]
        if hits:
            self.add("R4", PASTE_LEVEL, self.t["r4a"].format(n=len(hits)), hits)

    def r4(self) -> None:
        evs = self.of("tab_switch") + self.gaze_away()
        for label, frames in self.frames():
            frames = [(a, b) for a, b in frames if b > a]
            total = sum(b - a for a, b in frames)
            if total < CONTEXT_MIN_FRAME_S:
                continue
            clipped, inside = [], []
            for e in evs:
                for a, b in frames:
                    if e.start <= b and e.end >= a:
                        clipped.append((max(e.start, a), min(e.end, b)))
                        inside.append(e)
                        break
            share = _union_s(clipped) / total
            if share >= CONTEXT_SHARE:
                self.add("R4", "medium", self.t["r4"].format(what=label, p=_pct(share)), inside)

    def r5(self) -> None:
        gaze = self.gaze_away()
        if gaze and self.dur > 0:
            share = _union_s([(e.start, e.end) for e in gaze]) / self.dur
            if share > GAZE_TOTAL_SHARE:
                self.add("R5", "medium", self.t["r5"].format(p=_pct(share)), gaze)

    def r6(self) -> None:
        req = self.req
        gaps = self.of("recording_gap")
        if gaps:
            if sum(g.end - g.start for g in gaps) > RECORDING_GAP_S:  # same threshold as the parts branch below
                self.add("R6", "medium", self._gap_text([(g.start, g.end) for g in gaps]), gaps)
            return
        if _server_checked(req) or not req.recording_parts:
            return
        holes, cursor = [], req.started_at
        for p in sorted(req.recording_parts, key=lambda p: p.started_at):
            if p.started_at - cursor > 0:
                holes.append((cursor, min(p.started_at, req.ended_at)))
            cursor = max(cursor, p.ended_at)
        if req.ended_at > cursor:
            holes.append((cursor, req.ended_at))
        holes = [h for h in holes if h[1] > h[0]]
        if sum(b - a for a, b in holes) > RECORDING_GAP_S:
            self.add("R6", "medium", self._gap_text(holes), [], t=holes[0][0])

    def _gap_text(self, gaps: list[tuple[float, float]]) -> str:
        a, b = gaps[0]
        text = self.t["r6"].format(a=_clock(a - self.req.started_at), b=_clock(b - self.req.started_at),
                                   s=round(sum(y - x for x, y in gaps)))
        return text + (self.t["r6_more"].format(n=len(gaps) - 1) if len(gaps) > 1 else "")

    def r7(self) -> None:
        if self.req.phase != "screening":
            return
        tabs = self.of("tab_switch")
        hit: list[_Ev] = []
        used: set[str] = set()
        questions = 0
        windows = sorted(self.req.answer_windows, key=lambda w: w.asked_at)
        for i, w in enumerate(windows):
            # (Claude chọn) a window without an end (unanswered, or the candidate left mid-answer) runs to the next question,
            # so one tab switch is never counted for two questions; only the last one runs to the end of the session
            end = w.end if w.end is not None else (windows[i + 1].asked_at if i + 1 < len(windows) else self.req.ended_at)
            if end < w.asked_at:
                continue
            # a tab switch overlapping the window counts, but only for the first window it overlaps: one episode is never
            # counted for two questions
            in_window = [e for e in tabs if e.id not in used and e.start <= end and e.end >= w.asked_at]
            used.update(e.id for e in in_window)
            if in_window:
                questions += 1
                hit += in_window
        level = _level_by_count(questions, ANSWER_TAB_MEDIUM_QUESTIONS, ANSWER_TAB_HIGH_QUESTIONS)
        if level:
            self.add("R7", level, self.t["r7"].format(n=questions), hit)


def _pairs(firsts: list[_Ev], seconds: list[_Ev], max_gap: float) -> list[tuple[_Ev, _Ev]]:
    """Pairs where the second event starts after the first began and no later than ``max_gap`` after the first ended."""
    return [(a, b) for a in firsts for b in seconds if b.id != a.id and a.start <= b.start <= a.end + max_gap]


def _second_count(pairs: list[tuple[_Ev, _Ev]]) -> int:
    """How many distinct second events (pastes, tab switches ...) the pairs hold: two tab switches before one paste is one."""
    return len({b.id for _, b in pairs})


def _flat(pairs: list[tuple[_Ev, _Ev]]) -> list[_Ev]:
    return [e for pair in pairs for e in pair]


def _server_checked(req: RiskRequest) -> bool:
    """The server looked at the video: the backend says so (``server_checked``, never inferred from a missing
    ``server_video``), it is not still checking, did not list ``server_video`` as not checked, and a recording exists."""
    return req.server_checked and not req.server_checking and SERVER_VIDEO not in req.not_checked and bool(req.recording_parts)


def _is_run_marker(e: RiskEvent) -> bool:
    """What the frontend sends (uncounted) at the start of every browser proctor run."""
    d = e.details or {}
    return (e.kind == "detection_unsupported" and d.get("detector") == "usb") or (e.kind == "device_change" and bool(d.get("inventory")))


def _browser_ran(req: RiskRequest) -> bool:
    """The browser proctor ran: the frontend sends a device snapshot or an unsupported-USB marker (uncounted) at the start of
    every run. Without one, nothing proves the tab-switch or face detectors were ever on (proctoring off, the request lost)."""
    return any(_is_run_marker(e) for e in req.events)


def _coverage(req: RiskRequest) -> Coverage:
    """Required detectors (face, focus, recording) that ran, and everything that did not. Read from every event, also those
    HR dismissed: a detector that did not run stays not run."""
    unsupported = {str((e.details or {}).get("detector") or "") for e in req.events if e.kind == "detection_unsupported"}
    browser = _browser_ran(req)
    # a browser "face" in `not_checked` does not matter once the server checked the video
    face_ran = _server_checked(req) or (browser and req.ai_assist and "face" not in unsupported and "face" not in req.not_checked)
    ok = {
        "face": face_ran,
        "focus": browser,  # tab switches come from the browser only
        "recording": bool(req.recording_parts) and "recording" not in req.not_checked,
    }
    others = [n for n in [*req.not_checked, *sorted(unsupported)] if n and n not in REQUIRED and n != UNKNOWN_DETECTOR]
    not_checked = [n for n in REQUIRED if not ok[n]] + list(dict.fromkeys(others))
    return Coverage(checked=[n for n in REQUIRED if ok[n]], not_checked=not_checked)


def _names(t: dict, names: list[str]) -> str:
    return ", ".join(t["cov"].get(n, n) for n in names)


def assess(req: RiskRequest) -> RiskResult:
    """Risk level, reasons, findings and coverage of one phase, from its integrity events."""
    brain = _Brain(req)
    for rule in (brain.r1, brain.r2, brain.r3, brain.r4, brain.r4a, brain.r5, brain.r6, brain.r7):
        rule()
    findings = sorted(brain.findings, key=lambda f: (-_RANK[f.level], f.t, f.rule))
    coverage = _coverage(req)
    missing = [n for n in REQUIRED if n in coverage.not_checked]
    level = findings[0].level if findings else ("insufficient" if missing else "low")
    t = brain.t
    reasons = [f.text for f in findings]
    slots = MAX_REASONS - (1 if missing else 0)  # the last slot is kept for the missing-coverage reason
    if len(reasons) > slots:
        reasons = reasons[:slots - 1] + [t["more"].format(n=len(reasons) - slots + 1)]
    if not findings:
        reasons = [t["insufficient"].format(names=_names(t, missing)) if missing else t["none"]]
    elif missing:
        reasons.append(t["insufficient"].format(names=_names(t, missing)))
    note = [t["note_level"].format(l=t["level"][level])]
    if coverage.not_checked:
        note.append(t["note_cov"].format(names=_names(t, coverage.not_checked)))
    if req.server_checking:
        note.append(t["note_prov"])
    note.append(t["note_end"])
    logger.info("risk assess phase=%s events=%d level=%s findings=%d", req.phase, len(req.events), level, len(findings))
    # every "high" finding in time order (they come first in `findings`), each with what is still going on right now;
    # phase 2 never alerts, whatever the caller does. Faces only the browser saw are marked: live, the server has not yet
    # dropped pictures / posters
    alert = ""
    if req.live and level == "high" and req.phase in LIVE_ALERT_PHASES:
        alert = " ".join(f.text + (t["faces_unverified"] if id(f) in brain.unverified else "") + brain.live.get(id(f), "")
                         for f in findings if f.level == "high")
    return RiskResult(level=level, provisional=req.server_checking, reasons=reasons, findings=findings, coverage=coverage,
                      note=" ".join(note), alert=alert)
