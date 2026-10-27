"""Corpus schema + validator for the ground-truth data.

One interview = one folder. Everything the harness needs (transcript, human
scores, cheat labels) is stored in a fixed layout so it can be loaded without
conversion. Human scores reuse ``contracts.ScoreCard`` so human and Inspector
scores are directly comparable.

    corpus/<interview_id>/
        meta.json            # InterviewSample
        transcript.json      # contracts.TranscriptContract
        code.txt             # optional: candidate's submitted code
        cheat_labels.json    # optional: list[CheatLabel] (staged-cheat sessions)
        signals.json         # optional: raw browser signals logged while recording
        gold/<rater_id>.json         # GoldScore, tier 1 (content only), attempt 1
        gold/<rater_id>.retest.json  # optional: same rater re-scores later, attempt 2
        integrity_review.json  # optional: contracts.IntegrityReview (tier 2)
        inspector.json       # optional: AI output, filled by the harness later
        media/               # raw video/audio (kept out of git)

Validate a corpus:  python -m evaluation.corpus evaluation/corpus
"""

from __future__ import annotations

import json
import re
import sys
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from app.contracts import IntegrityReview, ScoreCard, SeniorityLevel, Track, TranscriptContract


class SessionType(str, Enum):
    mock = "mock"              # scored interview, no cheating
    staged_cheat = "staged_cheat"  # scripted cheating, labelled per segment
    honest_proctor = "honest_proctor"  # clean session used for false-positive rate


# Vocabulary shared with proctoring signals / the cheat-script doc.
# Kinds the Proctor Agent has a detector for (paste_blocked = FE blocked a paste
# from outside the editor and reported the attempt).
DETECTED_KINDS = {
    "secondary_monitor",  # precondition check (P9), not part of method-B statistics
    "tab_switch",
    "gaze_away",
    "multiple_faces",
    "phone_detected",
    "second_voice",
    "paste_blocked",
}
# Label-only kinds: no detector exists; used to measure the system's blind spots.
LABEL_ONLY_KINDS = {"external_help"}
CHEAT_KINDS = DETECTED_KINDS | LABEL_ONLY_KINDS


class CheatLabel(BaseModel):
    """One labelled cheating segment (ground truth for the Proctor Agent)."""

    kind: str
    start_s: float = Field(..., ge=0)
    end_s: float = Field(..., ge=0)
    note: str = ""

    @model_validator(mode="after")
    def _check(self) -> "CheatLabel":
        if self.end_s <= self.start_s:
            raise ValueError("end_s must be greater than start_s")
        if self.kind not in CHEAT_KINDS:
            raise ValueError(f"unknown cheat kind {self.kind!r}; use one of {sorted(CHEAT_KINDS)}")
        return self


class InterviewSample(BaseModel):
    """Metadata for one recorded session (``meta.json``)."""

    interview_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9_-]*$")
    session_type: SessionType
    participant_id: str = Field("", description="Anonymised candidate id, e.g. 'p01'.")
    track: Track
    seniority: SeniorityLevel
    position: str
    jd: str = Field(..., description="Job description text (or a short summary).")
    cv: str = Field("", description="Anonymised CV text; may be empty for non-scored sessions.")
    duration_s: float | None = None
    tests_passed: int | None = None  # from a real test run, never from a human/LLM
    tests_total: int | None = None
    notes: str = ""


class GoldScore(ScoreCard):
    """A human rater's tier-1 (content-only) ScoreCard.

    ``attempt`` 2 is a blind re-score by the same rater 1–2 weeks later, used to
    measure label stability when there is a single rater (decision #15).
    """

    interview_id: str
    rater_id: str
    attempt: int = Field(1, ge=1, le=2)


class LoadedSample(BaseModel):
    meta: InterviewSample
    transcript: TranscriptContract
    cheat_labels: list[CheatLabel] = Field(default_factory=list)
    gold: list[GoldScore] = Field(default_factory=list)
    integrity_review: IntegrityReview | None = None


def _norm(text: str) -> str:
    """Lowercase + collapse whitespace/punctuation for tolerant quote matching."""
    return re.sub(r"[\W_]+", " ", text.lower()).strip()


def load_sample(folder: Path) -> LoadedSample:
    """Load and schema-validate one interview folder."""
    meta = InterviewSample.model_validate_json((folder / "meta.json").read_text(encoding="utf-8"))
    transcript = TranscriptContract.model_validate_json((folder / "transcript.json").read_text(encoding="utf-8"))

    labels_path = folder / "cheat_labels.json"
    labels = (
        [CheatLabel.model_validate(x) for x in json.loads(labels_path.read_text(encoding="utf-8"))]
        if labels_path.exists()
        else []
    )
    gold = [
        GoldScore.model_validate_json(p.read_text(encoding="utf-8"))
        for p in sorted((folder / "gold").glob("*.json"))
    ]
    review_path = folder / "integrity_review.json"
    review = (
        IntegrityReview.model_validate_json(review_path.read_text(encoding="utf-8"))
        if review_path.exists()
        else None
    )
    return LoadedSample(
        meta=meta, transcript=transcript, cheat_labels=labels, gold=gold, integrity_review=review
    )


def check_sample(folder: Path) -> list[str]:
    """Return human-readable problems for one folder (empty list = OK)."""
    try:
        s = load_sample(folder)
    except Exception as e:  # schema/IO errors: report, don't crash the whole run
        return [f"{folder.name}: cannot load ({type(e).__name__}: {str(e)[:200]})"]

    problems: list[str] = []
    name = folder.name
    if s.meta.interview_id != name:
        problems.append(f"{name}: meta.interview_id {s.meta.interview_id!r} != folder name")
    if s.transcript.interview_id != s.meta.interview_id:
        problems.append(f"{name}: transcript.interview_id mismatch")

    st = s.meta.session_type
    if st == SessionType.staged_cheat and not s.cheat_labels:
        problems.append(f"{name}: staged_cheat session has no cheat_labels")
    if st in (SessionType.mock, SessionType.honest_proctor) and s.cheat_labels:
        problems.append(f"{name}: {st.value} session must not have cheat_labels")
    if st == SessionType.mock and not any(g.attempt == 1 for g in s.gold):
        problems.append(f"{name}: mock session has no tier-1 score (gold/<rater_id>.json, attempt 1)")

    # Evidence must be a real quote from the transcript (grounding of human labels too).
    haystack = _norm(" ".join(t.content for t in s.transcript.turns))
    seen: set[tuple[str, int]] = set()
    for g in s.gold:
        if (g.rater_id, g.attempt) in seen:
            problems.append(f"{name}: duplicate score for rater {g.rater_id} attempt {g.attempt}")
        seen.add((g.rater_id, g.attempt))
        if s.meta.participant_id and g.rater_id == s.meta.participant_id:
            problems.append(f"{name}/{g.rater_id}: rater scored their own session")
        if g.attempt == 2 and (g.rater_id, 1) not in {(x.rater_id, x.attempt) for x in s.gold}:
            problems.append(f"{name}/{g.rater_id}: re-score without a first score")
        if g.interview_id != s.meta.interview_id:
            problems.append(f"{name}/{g.rater_id}: interview_id mismatch")
        total_w = sum(c.weight for c in g.competencies)
        if g.competencies and abs(total_w - 1.0) > 0.05:
            problems.append(f"{name}/{g.rater_id}: competency weights sum to {total_w:.2f}, expected ~1.0")
        for c in g.competencies:
            if c.score > 0 and not c.evidence:
                problems.append(f"{name}/{g.rater_id}: '{c.name}' scored {c.score} without evidence")
            elif c.evidence and _norm(c.evidence) not in haystack:
                problems.append(f"{name}/{g.rater_id}: '{c.name}' evidence not found in transcript")
    return problems


def check_corpus(root: Path) -> tuple[int, list[str]]:
    folders = sorted(p for p in root.iterdir() if p.is_dir() and (p / "meta.json").exists())
    problems = [x for f in folders for x in check_sample(f)]
    return len(folders), problems


if __name__ == "__main__":
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "evaluation/corpus")
    n, problems = check_corpus(root)
    print(f"{n} interview folder(s) checked under {root}")
    for p in problems:
        print(" -", p)
    print("OK" if not problems else f"{len(problems)} problem(s)")
    sys.exit(1 if problems else 0)
