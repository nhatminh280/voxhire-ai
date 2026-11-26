"""Bank sync on start-up (SOW-03 §3.3) + helpers that strip secrets for browsers."""
import json
import logging
from pathlib import Path

from sqlalchemy import select

from . import config
from .entities import Problem, QuestionSet

log = logging.getLogger("bank")
SECRET_KEYS = ("reference_solution", "answer", "explanation")


def sync(db) -> dict:
    root = Path(config.BANK_DIR)
    stats = {"inserted": 0, "versioned": 0, "sets": 0}
    for fname in ("quiz.json", "coding.json"):
        f = root / fname
        if not f.exists():
            log.warning("bank file missing: %s", f)
            continue
        for item in json.loads(f.read_text())["items"]:
            kind = "quiz" if fname == "quiz.json" else "dsa"
            content = {k: v for k, v in item.items() if k not in ("id", "kind")}
            latest = db.scalars(select(Problem).where(Problem.id == item["id"])
                                .order_by(Problem.version.desc())).first()
            if latest and latest.content == content:
                continue
            version = (latest.version + 1) if latest else 1
            db.add(Problem(pk=f"{item['id']}@{version}", id=item["id"], version=version, kind=kind,
                           status="approved", title=item.get("title") or item.get("question", "")[:80],
                           topic=item.get("topic", ""), difficulty=item.get("difficulty", "medium"),
                           language=item.get("language", "en"), content=content))
            if latest:
                latest.status = "retired"
                stats["versioned"] += 1
            else:
                stats["inserted"] += 1
    f = root / "screening.json"
    if f.exists():
        for s in json.loads(f.read_text())["items"]:
            row = db.get(QuestionSet, s["id"])
            if row is None:
                db.add(QuestionSet(id=s["id"], name=s["name"], language=s.get("language", "en"),
                                   questions=s["questions"], status="approved"))
                stats["sets"] += 1
            elif row.questions != s["questions"] or row.name != s["name"]:
                row.questions, row.name = s["questions"], s["name"]
    db.commit()
    log.info("bank sync: %s", stats)
    return stats


def latest_approved(db, kind: str | None = None) -> list[Problem]:
    q = select(Problem).where(Problem.status == "approved")
    if kind:
        q = q.where(Problem.kind == kind)
    return list(db.scalars(q.order_by(Problem.topic, Problem.title)))


def resolve(db, ref: str) -> Problem | None:
    if "@" in ref:
        return db.get(Problem, ref)
    return db.scalars(select(Problem).where(Problem.id == ref).order_by(Problem.version.desc())).first()


def public_problem(p: Problem, for_hr: bool = False) -> dict:
    """What a browser may see. Candidates: no answer key, no hidden tests, no reference."""
    c = dict(p.content)
    out = {"ref": p.pk, "id": p.id, "version": p.version, "kind": p.kind, "status": p.status,
           "title": p.title, "topic": p.topic, "difficulty": p.difficulty, "language": p.language}
    if p.kind == "quiz":
        out.update(question=c["question"], options=c["options"], est_seconds=c.get("est_seconds", 60),
                   tags=c.get("tags", []))
        if for_hr:
            out.update(answer=c.get("answer"), explanation=c.get("explanation"))
    else:
        out.update(statement=c["statement"], languages=c.get("languages", []), starter_code=c.get("starter_code", {}),
                   est_minutes=c.get("est_minutes", 20), tags=c.get("tags", []),
                   samples=[{"stdin": t["stdin"], "stdout": t["stdout"]} for t in c.get("tests", []) if not t.get("hidden")],
                   test_count=len(c.get("tests", [])))
        if for_hr:
            out["hidden_count"] = sum(1 for t in c.get("tests", []) if t.get("hidden"))
    return out
