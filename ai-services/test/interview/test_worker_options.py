"""Worker options and import weight of the voice worker (R1 C4)."""

import os
import subprocess
import sys
from pathlib import Path

from app.agents.interview.agent import build_worker_options

_AI_SERVICES = Path(__file__).resolve().parents[2]


def test_one_idle_process():
    assert build_worker_options().num_idle_processes == 1


def test_turn_detector_not_imported_at_module_load():
    code = (
        "import app.agents.interview.room.wiring, sys; "
        "print('livekit.plugins.turn_detector' in sys.modules)"
    )
    # Only what the interpreter needs: no inherited config that could pull the plugin in.
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "SYSTEMROOT")}
    out = subprocess.run(
        [sys.executable, "-W", "ignore", "-c", code],
        cwd=_AI_SERVICES, env=env, capture_output=True, text=True, timeout=120,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "False"


def test_turn_detector_runner_registered():
    # A fresh interpreter: the registry is per process, and another test may already have imported the plugin.
    # The worker starts its inference process only for runners registered before run_app, so the main process
    # must register the multilingual runner (the one MultilingualModel calls).
    code = (
        "from livekit.agents.inference_runner import _InferenceRunner as R; "
        "from app.agents.interview.agent import _register_turn_detector_runner; "
        "before = 'lk_end_of_utterance_multilingual' in R.registered_runners; "
        "_register_turn_detector_runner(); "
        "print(before, 'lk_end_of_utterance_multilingual' in R.registered_runners)"
    )
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "SYSTEMROOT")}
    out = subprocess.run(
        [sys.executable, "-W", "ignore", "-c", code],
        cwd=_AI_SERVICES, env=env, capture_output=True, text=True, timeout=120,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "False True"
