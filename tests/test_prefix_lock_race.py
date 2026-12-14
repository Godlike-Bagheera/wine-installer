#!/usr/bin/env python3
"""ensure_prefix: гонка захвата boot-lock (проверка и запись раздельны).

Окно гонки воспроизводится детерминированно: чужой живой lock появляется
в момент создания каталога префикса — уже ПОСЛЕ нашей проверки, но ещё
ДО нашей записи. Захват обязан быть атомарным (O_CREAT|O_EXCL), иначе
два одновременных старта запускают wineboot поверх друг друга и затирают
pid владельца lock.
"""
import os
import shutil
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
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_lr_")

from modules import prefix  # noqa: E402
from modules.config import WINE_PREFIX  # noqa: E402

fails = []


def check(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


PREFIX = Path(WINE_PREFIX)
S32 = PREFIX / "drive_c" / "windows" / "system32"
MARKER = PREFIX / ".wineboot_done"
LOCK = PREFIX / ".wineboot_lock"
OTHER_PID = 99999


def reset():
    if PREFIX.exists():
        shutil.rmtree(PREFIX)
    PREFIX.mkdir(parents=True)


def fake_boot(*a, **k):
    S32.mkdir(parents=True, exist_ok=True)
    return subprocess.CompletedProcess(a[0], 0)


print("== 1. чужой lock возник в окне гонки -> ждём, поверх не стартуем ==")
reset()
real_mkdir = Path.mkdir
armed = {"fired": False}


def racing_mkdir(self, *a, **k):
    res = real_mkdir(self, *a, **k)
    if self == PREFIX and not armed["fired"]:
        armed["fired"] = True
        LOCK.write_text(f"{OTHER_PID},{time.time()}", encoding="utf-8")
    return res


def finish_later():
    time.sleep(0.15)
    S32.mkdir(parents=True, exist_ok=True)
    MARKER.write_text("1", encoding="utf-8")


with mock.patch.object(Path, "mkdir", racing_mkdir), \
     mock.patch.object(prefix, "_pid_alive", return_value=True), \
     mock.patch.object(prefix, "_BOOT_WAIT_S", 5), \
     mock.patch.object(prefix, "_BOOT_POLL_S", 0.02), \
     mock.patch.object(prefix, "get_wine_env", return_value={}), \
     mock.patch.object(prefix.subprocess, "run", side_effect=fake_boot) as mr:
    th = threading.Thread(target=finish_later)
    th.start()
    res = prefix.ensure_prefix()
    th.join()
check("окно гонки реально сработало", armed["fired"] is True)
check("дождались чужой boot -> True", res is True)
check("свой wineboot НЕ запущен поверх", mr.call_count == 0)
check("pid владельца lock не затёрт",
      LOCK.exists() and LOCK.read_text(encoding="utf-8").split(",")[0] == str(OTHER_PID))

print("== 2. битый lock (мусор) -> снимаем и делаем свой boot ==")
reset()
LOCK.write_text("мусор-без-запятой", encoding="utf-8")
with mock.patch.object(prefix, "get_wine_env", return_value={}), \
     mock.patch.object(prefix.subprocess, "run", side_effect=fake_boot) as mr:
    res = prefix.ensure_prefix()
check("битый lock не блокирует создание", res is True and mr.call_count == 1)
check("lock снят после boot", not LOCK.exists())

print("== 3. чужой живой boot завис -> False, чужой lock цел ==")
reset()
LOCK.write_text(f"{OTHER_PID},{time.time()}", encoding="utf-8")
with mock.patch.object(prefix, "_pid_alive", return_value=True), \
     mock.patch.object(prefix, "_BOOT_WAIT_S", 0.1), \
     mock.patch.object(prefix, "_BOOT_POLL_S", 0.02), \
     mock.patch.object(prefix, "get_wine_env", return_value={}), \
     mock.patch.object(prefix.subprocess, "run", side_effect=fake_boot) as mr:
    res = prefix.ensure_prefix()
check("зависший чужой boot -> False", res is False)
check("wineboot поверх не запущен", mr.call_count == 0)
check("чужой lock не удалён", LOCK.exists())

print("== 4. протухший lock (мёртвый pid) -> свой boot ==")
reset()
LOCK.write_text(f"{OTHER_PID},{time.time()}", encoding="utf-8")
with mock.patch.object(prefix, "_pid_alive", return_value=False), \
     mock.patch.object(prefix, "get_wine_env", return_value={}), \
     mock.patch.object(prefix.subprocess, "run", side_effect=fake_boot) as mr:
    res = prefix.ensure_prefix()
check("протухший lock -> свой boot", res is True and mr.call_count == 1)
check("lock снят после boot", not LOCK.exists())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ LOCK-ГОНКИ ПРОЙДЕНЫ")
