"""JSONL logs (docs/thiet-ke-bo-xuong.md §7).

- ``<id>.session.jsonl``: one line per processed event (from → to, rejection, effects).
- ``<id>.questions.jsonl``: one line per question the agent asked, with variant,
  source and guard result: the data the human labels blind for claim B (I15).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.contracts import InterviewContext


class SessionLogger:
    def __init__(self, log_dir: Path | str) -> None:
        self.dir = Path(log_dir)
        self.dir.mkdir(parents=True, exist_ok=True)

    def session_path(self, interview_id: str) -> Path:
        return self.dir / f"{interview_id}.session.jsonl"

    def questions_path(self, interview_id: str) -> Path:
        return self.dir / f"{interview_id}.questions.jsonl"

    def reset(self, interview_id: str) -> None:
        """Start a fresh log for this id (a rerun replaces the old one)."""
        for path in (self.session_path(interview_id), self.questions_path(interview_id)):
            path.unlink(missing_ok=True)

    def write_trace(self, interview_id: str, trace: list[dict[str, Any]]) -> None:
        with self.session_path(interview_id).open("a", encoding="utf-8") as fh:
            for entry in trace:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def write_questions(self, ctx: InterviewContext) -> None:
        """Rewrite the question log of every attempt, previous attempts first (#27)."""
        attempts = [a.question_log for a in ctx.history] + [ctx.question_log]
        with self.questions_path(ctx.interview_id).open("w", encoding="utf-8") as fh:
            for n, log in enumerate(attempts, start=1):
                for q in log:
                    fh.write(json.dumps({"attempt": n, **q.model_dump(mode="json")}, ensure_ascii=False) + "\n")
