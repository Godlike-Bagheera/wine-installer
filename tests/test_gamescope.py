#!/usr/bin/env python3
"""Этап 5: gamescope + FSR — wiring команды, FSR-флаги, non-blocking."""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_gs_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import gamescope as gs   # noqa: E402
from modules import state, launcher   # noqa: E402
from modules.config import DEFAULT_SETTINGS  # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="gs_"))
exe = tmp / "game.exe"; exe.write_bytes(b"MZ fake")

print("== 1. build_wrapper FSR ==")
w = gs.build_wrapper(["wine", "game.exe"], fsr=True, sharpness=5)
check("FSR фильтр -F fsr", "-F" in w and "fsr" in w)
check("FSR фильтр -F fsr (без несуществующего -U)", "-F" in w and "fsr" in w and "-U" not in w)
check("--sharpness", "--sharpness" in w and "5" in w)
check("рендер ниже родного (-w 1280 -h 720)", "-w" in w and "1280" in w and "720" in w)
check("вывод 1080p (-W 1920 -H 1080)", "-W" in w and "1920" in w)
check("разделитель --", "--" in w)
check("команда игры в хвосте", w[-2:] == ["wine", "game.exe"])
w2 = gs.build_wrapper(["wine", "game.exe"], fsr=False)
check("без FSR нет -F fsr", "-F" not in w2)

print("== 2. _build_cmd wiring ==")
state.USE_GAMESCOPE = True
state.USE_GAMESCOPE_FSR = True
with mock.patch.object(gs, "find_gamescope", return_value="/usr/bin/gamescope"):
    cmd = launcher._build_cmd(exe, use_gm=False)
check("gamescope первым", cmd[0] == "/usr/bin/gamescope")
check("FSR-флаги при включении", "-F" in cmd and "fsr" in cmd and "-U" not in cmd)
state.USE_GAMESCOPE_FSR = False
with mock.patch.object(gs, "find_gamescope", return_value="/usr/bin/gamescope"):
    cmd2 = launcher._build_cmd(exe, use_gm=False)
check("без FSR нет -F", "-F" not in cmd2)
check("gamescope всё ещё обёртка", cmd2[0] == "/usr/bin/gamescope")

print("== 3. Non-blocking: gamescope нет ==")
with mock.patch.object(gs, "find_gamescope", return_value=None), \
     mock.patch.object(gs, "download_gamescope", return_value=None):
    cmd3 = launcher._build_cmd(exe, use_gm=False)
check("без gamescope запуск не блокируется", "gamescope" not in cmd3[0])
check("команда игры сохранена", str(exe) in cmd3)
state.USE_GAMESCOPE = False

print("== 4. find_gamescope portable ==")
fake = gs.GAMESCOPE_APPIMAGE
fake.parent.mkdir(parents=True, exist_ok=True)
fake.write_bytes(b"#!/bin/sh\n"); fake.chmod(0o755)
with mock.patch.object(gs.shutil, "which", return_value=None):
    check("portable AppImage найден", gs.find_gamescope() == str(fake))
with mock.patch.object(gs.shutil, "which", return_value="/usr/bin/gamescope"):
    check("системный gamescope приоритетнее", gs.find_gamescope() == "/usr/bin/gamescope")
check("admin_hint содержит dnf", "dnf" in gs.admin_hint())

print("== 5. Настройка ==")
check("use_gamescope_fsr в DEFAULT_SETTINGS", "use_gamescope_fsr" in DEFAULT_SETTINGS)
check("state.USE_GAMESCOPE_FSR существует", hasattr(state, "USE_GAMESCOPE_FSR"))

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ GAMESCOPE+FSR ПРОЙДЕНЫ")
