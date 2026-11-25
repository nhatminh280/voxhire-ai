"""The two routing arms: ``default`` (no ``provider`` in extra_body) and ``pinned`` (configs/llm.toml as loaded)."""

from __future__ import annotations

from app.llm.errors import LlmConfigError
from app.llm.settings import LlmSettings

ARMS = ("default", "pinned")
PINNED_AGENTS = ("interview", "guard")  # the agents whose extra_body carries the ``provider`` pin


def arm_settings(settings: LlmSettings, arm: str) -> LlmSettings:
    """Settings for one arm, as a deep copy: the loaded ``settings`` is never changed.

    ``default`` removes the ``provider`` key from the pinned agents' extra_body (everything else stays, so the
    request differs only in routing). ``pinned`` is the config as loaded, and must really pin both agents,
    otherwise the comparison would be default against default.
    """
    if arm not in ARMS:
        raise ValueError(f"unknown arm {arm!r}; expected one of {ARMS}")
    copy = settings.model_copy(deep=True)
    for agent in PINNED_AGENTS:
        body = copy.for_agent(agent).extra_body
        if arm == "default":
            body.pop("provider", None)
        elif "provider" not in body:
            raise LlmConfigError(f"agent {agent!r} has no `provider` in extra_body: the pinned arm would equal the default")
    return copy
