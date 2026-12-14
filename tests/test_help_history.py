#!/usr/bin/env python3
"""help: топ частых из истории в короткой справке (без ломки лимита строк)."""
import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_hh_")

from modules import help as hm, ui, settings  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


def cap():
    buf = io.StringIO()
    with redirect_stdout(buf):
        ui.cmd_help("")
    return buf.getvalue()


print("== 1. с историей -> частые показаны ==")
hist = {"games": [{"path": "/g/Portal.exe", "count": 9},
                  {"path": "/g/Minecraft.exe", "count": 5},
                  {"path": "/g/Game.exe", "count": 1}], "last_game": None}
with mock.patch.object(settings, "load_history", return_value=hist):
    out = cap()
check("частые из истории показаны", "Частые из истории" in out)
check("топ-игра Portal видна", "Portal" in out)
n_cmd = len([l for l in out.splitlines() if " — " in l])
check("лимит строк команд не нарушен (<=14)", n_cmd <= 14)
check("maxfps на месте", "maxfps" in out)
check("help all на месте", "help all" in out)

print("== 2. без истории -> не падаем, строки нет ==")
with mock.patch.object(settings, "load_history", return_value={"games": [], "last_game": None}):
    out2 = cap()
check("без истории строки нет", "Частые из истории" not in out2)
check("справка всё равно есть", "maxfps" in out2)

print("== 3. битая история -> не падаем ==")
with mock.patch.object(settings, "load_history", side_effect=OSError("boom")):
    out3 = cap()
check("битая история не роняет help", "maxfps" in out3)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ HELP-ИСТОРИИ ПРОЙДЕНЫ")
