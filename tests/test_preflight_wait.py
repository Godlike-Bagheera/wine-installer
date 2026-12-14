#!/usr/bin/env python3
"""Preflight: ожидание чужого wineboot, идемпотентность, отсутствие сети.
Холодный/прогретый кэш шейдеров покрыт test_shader_cache.py — здесь preflight."""
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_pf_")

from modules import prefix  # noqa: E402
from modules.config import WINE_PREFIX  # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


PREFIX = Path(WINE_PREFIX)
S32 = PREFIX / "drive_c" / "windows" / "system32"
MARKER = PREFIX / ".wineboot_done"
LOCK = PREFIX / ".wineboot_lock"


def reset():
    import shutil
    if PREFIX.exists():
        shutil.rmtree(PREFIX)
    PREFIX.mkdir(parents=True)


def fake_run_creates(*a, **k):
    S32.mkdir(parents=True, exist_ok=True)
    return subprocess.CompletedProcess(a[0], 0)


print("== 1. чужой живой boot -> ждём, wineboot не зовём ==")
reset()
LOCK.write_text(f"99999,{time.time()}")


def finish_later():
    time.sleep(0.15)
    S32.mkdir(parents=True, exist_ok=True)
    MARKER.write_text("1")


with mock.patch.object(prefix, "_pid_alive", return_value=True), \
     mock.patch.object(prefix, "_BOOT_WAIT_S", 5), \
     mock.patch.object(prefix, "_BOOT_POLL_S", 0.02), \
     mock.patch.object(prefix, "get_wine_env", return_value={}), \
     mock.patch.object(prefix.subprocess, "run", side_effect=fake_run_creates) as mr:
    th = threading.Thread(target=finish_later)
    th.start()
    res = prefix.ensure_prefix()
    th.join()
check("префикс готов (дождались)", res is True)
check("свой wineboot НЕ запущен поверх", mr.call_count == 0)

print("== 2. чужой boot завис -> False, поверх не стартуем ==")
reset()
LOCK.write_text(f"99999,{time.time()}")
with mock.patch.object(prefix, "_pid_alive", return_value=True), \
     mock.patch.object(prefix, "_BOOT_WAIT_S", 0.1), \
     mock.patch.object(prefix, "_BOOT_POLL_S", 0.02), \
     mock.patch.object(prefix, "get_wine_env", return_value={}), \
     mock.patch.object(prefix.subprocess, "run", side_effect=fake_run_creates) as mr:
    res = prefix.ensure_prefix()
check("зависший чужой boot -> False", res is False)
check("wineboot не запущен поверх зависшего", mr.call_count == 0)

print("== 3. протухший lock (мёртвый pid) -> свой boot ==")
reset()
LOCK.write_text(f"99999,{time.time()}")
with mock.patch.object(prefix, "_pid_alive", return_value=False), \
     mock.patch.object(prefix, "get_wine_env", return_value={}), \
     mock.patch.object(prefix.subprocess, "run", side_effect=fake_run_creates) as mr:
    res = prefix.ensure_prefix()
check("протухший lock -> свой boot отработал", res is True and mr.call_count == 1)
check("lock снят после boot", not LOCK.exists())

print("== 4. повторный запуск (готов) -> идемпотентно, без wineboot ==")
reset()
S32.mkdir(parents=True)
MARKER.write_text("1")
with mock.patch.object(prefix.subprocess, "run", side_effect=fake_run_creates) as mr:
    res = prefix.ensure_prefix()
check("готовый префикс -> True без wineboot", res is True and mr.call_count == 0)

print("== 5. отсутствие сети не блокирует создание ==")
reset()
with mock.patch.object(prefix, "get_wine_env", return_value={}), \
     mock.patch.object(prefix.subprocess, "run", side_effect=fake_run_creates), \
     mock.patch("socket.socket", side_effect=OSError("network down")):
    res = prefix.ensure_prefix()
check("без сети префикс создаётся", res is True)

print("== 6. свой lock жив во время boot и снимается после ==")
reset()
seen = {}


def run_check_lock(*a, **k):
    seen["lock_during"] = LOCK.exists()
    S32.mkdir(parents=True, exist_ok=True)
    return subprocess.CompletedProcess(a[0], 0)


with mock.patch.object(prefix, "get_wine_env", return_value={}), \
     mock.patch.object(prefix.subprocess, "run", side_effect=run_check_lock):
    res = prefix.ensure_prefix()
check("lock присутствует во время boot", seen.get("lock_during") is True)
check("lock снят после успешного boot", res is True and not LOCK.exists())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ PREFLIGHT ПРОЙДЕНЫ")
