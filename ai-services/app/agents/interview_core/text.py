"""Re-export shim: the implementation lives in ``app.text_vi`` (shared with the orchestrator)."""

from app.text_vi import contains_phrase, fold, has_vietnamese_marks

__all__ = ["contains_phrase", "fold", "has_vietnamese_marks"]
