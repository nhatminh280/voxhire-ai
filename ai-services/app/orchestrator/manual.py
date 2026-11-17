"""Manual mode: play the candidate and HR from the terminal (docs/thiet-ke-bo-xuong.md §8b).

    python -m app.orchestrator.run --manual --level intern --variant V3

Same FSM, fake clock and mocks as the scenario runner: no separate rules. Every
event command happens one second after the previous one; ``tua`` moves the clock
forward. ``luu`` saves the session as a scenario that replays exactly.
"""

from __future__ import annotations

import math
import shlex
from collections.abc import Callable
from pathlib import Path

from app.orchestrator.adapters.mock import mock_ports
from app.contracts import (
    AgentFailed,
    CandidateJoined,
    CandidateLeft,
    CandidateRejoined,
    CandidateSpoke,
    CodeRun,
    CodeSnapshot,
    Event,
    HrChoice,
    HrDecision,
    IntegrityReview,
    InterviewRequest,
    InterviewState,
    PartSubmitted,
    PrecheckResult,
    ProctorSignal,
    QuizAnswered,
    ReviewSubmitted,
    SeniorityLevel,
    Severity,
    SignalReceived,
    TestFailure,
    Tick,
    Variant,
)
from app.orchestrator.store.graph import Session
from app.orchestrator.logs import SessionLogger
from app.orchestrator.run import SCENARIO_DIR, describe, fmt_ts, summary
from app.orchestrator.scenario import Driver, save_scenario

HELP = """Lệnh (mỗi lệnh xảy ra 1 giây sau lệnh trước):
  vao | roi | vao_lai              ứng viên vào phòng / rời phòng / vào lại
  kiem_dat | kiem_truot [lý do]    kiểm thiết bị đạt (kèm đồng ý ghi hình) / không đạt
  tl <câu> <A-D>                   trả lời trắc nghiệm (câu đánh số từ 1)
  nop                              nộp trắc nghiệm hoặc bài code đang làm
  noi <câu nói>                    ứng viên nói (câu có dấu cách thì đặt trong '...')
  code <nội dung>                  lưu code hiện tại
  chay <qua>/<tong>                chạy test, ví dụ: chay 2/5
                                   kèm case fail: chay 2/3 | <input> | <mong đợi> | <nhận được>
                                   (nhiều case ngăn bằng ;, mỗi case đủ 3 phần)
  tua <phút>                       tua đồng hồ, ví dụ: tua 6 | tua 0.5 | tua 1440
  tin_hieu <loại>                  tín hiệu gian lận, ví dụ: tin_hieu phone_detected
  hr <cham|huy|hen_lai> [phút]     HR bấm; hen_lai: hẹn lại sau bao nhiêu phút (mặc định 60)
  xem_lai <xac_nhan|bac_bo>        người xem video kết luận mọi đợt
  loi_agent                        giả lập agent lỗi
  trang_thai | log | luu <tên> | giup | thoat"""

_HR = {"cham": HrChoice.score_partial, "huy": HrChoice.cancel, "hen_lai": HrChoice.reschedule}
_REVIEW = {"xac_nhan": True, "bac_bo": False}


def manual_request(level: SeniorityLevel) -> InterviewRequest:
    return InterviewRequest(candidate_name="Bạn", position=f"Vị trí thử tay ({level.value})",
                            jd="Python, SQL, Docker", cv="Đồ án dùng Python và SQL",
                            level=level, scheduled_at=3600)


def _positive_minutes(text: str) -> float:
    """Minutes typed by hand: positive and small enough to stay a real time (time never runs backwards)."""
    minutes = float(text)
    if not (math.isfinite(minutes * 60) and minutes > 0):
        raise ValueError("số phút phải là số dương, ví dụ: tua 3")
    return minutes


class ManualConsole:
    def __init__(self, driver: Driver, request: InterviewRequest, variant: Variant,
                 out: Callable[[str], None] = print) -> None:
        self.d, self.request, self.variant, self.out = driver, request, variant, out
        self.t0 = request.scheduled_at

    def handle(self, line: str) -> bool:
        """Run one command line; ``False`` means quit."""
        try:
            parts = shlex.split(line)
        except ValueError as exc:  # e.g. an unclosed quote
            self.out(f"Không hiểu lệnh: {exc}")
            return True
        if not parts:
            return True
        cmd, args = parts[0], parts[1:]
        if cmd == "thoat":
            return False
        if cmd == "giup":
            self.out(HELP)
        elif cmd == "trang_thai":
            self._status()
        elif cmd == "log":
            for entry in self.d.trace[-15:]:
                for text in describe(entry, self.t0):
                    self.out(text)
        elif cmd == "luu":
            self._save(args)
        else:
            self._send(cmd, args)
        return True

    def _send(self, cmd: str, args: list[str]) -> None:
        try:
            event = self._event(cmd, args, self.d.clock + 1)
        except (IndexError, KeyError, ValueError) as exc:  # wrong arguments (pydantic errors are ValueError)
            self.out(f"Sai tham số cho '{cmd}': {exc}. Gõ 'giup' để xem cách dùng.")
            return
        if event is None:
            self.out(f"Không có lệnh '{cmd}'. Gõ 'giup'.")
            return
        for entry in self.d.send(event):
            for text in describe(entry, self.t0):
                self.out(text)
        self.out(f"  ⇒ {self.d.ctx.state.value}  [{fmt_ts(self.d.clock, self.t0)}]")

    def _event(self, cmd: str, args: list[str], ts: float) -> Event | None:
        if cmd == "vao":
            return CandidateJoined(ts=ts)
        if cmd == "roi":
            return CandidateLeft(ts=ts)
        if cmd == "vao_lai":
            return CandidateRejoined(ts=ts)
        if cmd == "kiem_dat":
            return PrecheckResult(ts=ts, passed=True, consent=True)
        if cmd == "kiem_truot":
            return PrecheckResult(ts=ts, passed=False, detail=" ".join(args))
        if cmd == "tl":
            return QuizAnswered(ts=ts, index=int(args[0]) - 1, choice=args[1].upper())
        if cmd == "nop":
            return PartSubmitted(ts=ts)
        if cmd == "noi":
            return CandidateSpoke(ts=ts, text=" ".join(args))
        if cmd == "code":
            return CodeSnapshot(ts=ts, code=" ".join(args))
        if cmd == "chay":
            head, *rest = " ".join(args).split(";")
            counts, *first = (part.strip() for part in head.split("|"))
            cases = ([first] if first or rest else []) + [[p.strip() for p in chunk.split("|")] for chunk in rest]
            if any(len(c) != 3 for c in cases):
                raise ValueError("mỗi case fail cần đủ 3 phần: <input> | <mong đợi> | <nhận được>")
            passed, total = counts.split("/")
            return CodeRun(ts=ts, passed=int(passed), total=int(total),
                           failures=[TestFailure(input=i, expected=e, got=g) for i, e, g in cases])
        if cmd == "tua":
            return Tick(ts=self.d.clock + _positive_minutes(args[0]) * 60)
        if cmd == "tin_hieu":
            return SignalReceived(ts=ts, signal=ProctorSignal(kind=args[0], severity=Severity.high, ts=ts))
        if cmd == "hr":
            choice = _HR[args[0]]
            minutes = _positive_minutes(args[1]) if len(args) > 1 else 60.0
            new = ts + minutes * 60 if choice == HrChoice.reschedule else None
            return HrDecision(ts=ts, choice=choice, actor="hr (chạy tay)", new_scheduled_at=new)
        if cmd == "xem_lai":
            confirm = _REVIEW[args[0]]
            episodes = self.d.ctx.risk.episodes if self.d.ctx.risk else []
            return ReviewSubmitted(ts=ts, review=IntegrityReview(
                reviewer="manual", confirmed=episodes if confirm else [], dismissed=[] if confirm else episodes))
        if cmd == "loi_agent":
            return AgentFailed(ts=ts, agent="manual", error="giả lập lỗi")
        return None

    def _status(self) -> None:
        c = self.d.ctx
        left = f", còn {(c.deadline - self.d.clock) / 60:.1f} phút tới hạn" if c.deadline else ""
        item = (f", bài {c.problem_index + 1}/{len(c.directive.problems)}"
                if c.state == InterviewState.in_coding else "")
        self.out(f"[{fmt_ts(self.d.clock, self.t0)}] {c.state.value}{item}{left}")
        for text in summary(c):
            self.out("  " + text)

    def _save(self, args: list[str]) -> None:
        if not args:
            self.out("Cần tên: luu <tên> hoặc luu <đường/dẫn.json>")
            return
        path = Path(args[0])
        if path.suffix != ".json" and len(path.parts) == 1:
            path = SCENARIO_DIR / "manual" / f"{args[0]}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        save_scenario(path, name=path.stem, request=self.request, variant=self.variant,
                      events=self.d.sent, expect={"state": self.d.ctx.state.value},
                      description="Lưu từ chế độ chạy tay")
        self.out(f"Đã lưu {len(self.d.sent)} sự kiện vào {path}")


def run_manual(level: SeniorityLevel, variant: Variant, input_fn: Callable[[str], str] | None = None,
               out: Callable[[str], None] = print, log_dir: str | None = None, live: bool = False) -> int:
    read = input_fn or input  # looked up at call time, so tests can replace builtins.input
    request = manual_request(level)
    if live:
        from app.orchestrator.adapters.live import live_ports  # lazy: only a live run needs the LLM stack

        ports = live_ports()
    else:
        ports = mock_ports()
    session = Session.create(f"manual-{level.value}-{variant.value}", request, variant, ports)
    logger = SessionLogger(log_dir) if log_dir else None
    driver = Driver(session, clock=request.scheduled_at - 1, logger=logger)
    console = ManualConsole(driver, request, variant, out)
    out(f"Chế độ chạy tay: cấp {level.value}, phiên bản {variant.value}. "
        "Bây giờ là đúng giờ hẹn (T+00:00). Gõ 'giup' để xem lệnh.")
    while True:
        try:
            line = read("> ")
        except EOFError:
            return 0
        except KeyboardInterrupt:  # keep the unsaved session: quitting is explicit
            out("\n(Ctrl+C) Buổi vẫn còn. Gõ 'luu <tên>' để lưu, 'thoat' để thoát.")
            continue
        if not console.handle(line):
            return 0
