import gc
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT_DIR))

tmp = tempfile.mkdtemp(prefix="ciq_rss_")
os.environ["DB_PATH"] = str(Path(tmp) / "c.db")
os.environ["USERS_DB_PATH"] = str(Path(tmp) / "u.db")

import psutil
from backend.app.repositories.session_repository import session_repo
from backend.app.services.video_service import video_service

proc = psutil.Process()
rss_idle = proc.memory_info().rss / (1024 * 1024)
peak = rss_idle
stop = False


def monitor():
    global peak
    while not stop:
        r = proc.memory_info().rss / (1024 * 1024)
        if r > peak:
            peak = r
        time.sleep(0.05)


t = threading.Thread(target=monitor, daemon=True)
t.start()

clip = (ROOT_DIR / "backend" / "tests" / "fixtures" / "user_cover_drive.mp4").resolve()
sid = "rss_probe_1"
session_repo.create_session(
    sid,
    video_filename=clip.name,
    original_path=str(clip),
    shot_type="Cover Drive",
    user_id="rss_user",
)
video_service.process_video_session(sid)

stop = True
t.join(timeout=1.0)
gc.collect()
rss_after = proc.memory_info().rss / (1024 * 1024)
s = session_repo.get_session(sid)
score = (s.get("result") or {}).get("overall_technique_score")
status = s.get("status")
print(f"CLIP={clip.name}")
print(f"IDLE_RSS_MB={rss_idle:.1f}")
print(f"PEAK_RSS_MB={peak:.1f}")
print(f"AFTER_GC_RSS_MB={rss_after:.1f}")
print(f"STATUS={status}")
print(f"SCORE={score}")
