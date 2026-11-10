"""Cho `import metrics, manifests, cost` và `import app...` chạy từ thư mục nào cũng được."""
import sys
from pathlib import Path

ASR_FIX = Path(__file__).resolve().parents[1]
AI_SERVICES = ASR_FIX.parents[1]
for p in (AI_SERVICES, ASR_FIX):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
