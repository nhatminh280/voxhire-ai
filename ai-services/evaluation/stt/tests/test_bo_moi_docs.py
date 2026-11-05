"""README states the NC licence of the new sets and documents the new commands."""
from pathlib import Path

STT_DIR = Path(__file__).resolve().parent.parent


def test_readme_states_by_nc_and_new_commands():
    readme = (STT_DIR / "README.md").read_text()
    for needle in ("CC BY-NC", "run_bo_moi.py", "score_sets.py", "report_bo_moi.py",
                   "prepare.py --sets fleurs,techtest", "runs/bo-moi"):
        assert needle in readme, needle
