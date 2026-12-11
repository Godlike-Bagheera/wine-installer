#!/usr/bin/env python3
# HUD: DXVK-счётчик fps, подкоманда hud dxvk, честный MangoHud, обёртка.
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
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_hud_")

from modules import mangohud as mh, state, launcher, prefix  # noqa: E402
from modules.settings import load_settings, save_settings, apply_settings  # noqa: E402
from modules.commands_extra import cmd_maxfps  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="hud_"))
exe = tmp / "g.exe"
exe.write_bytes(b"MZ")

print("== 1. hud dxvk on|off ==")
mh.cmd_hud("dxvk on")
check("dxvk on -> use_dxvk_hud", load_settings().get("use_dxvk_hud") is True)
check("dxvk on -> state", state.USE_DXVK_HUD is True)
mh.cmd_hud("dxvk off")
check("dxvk off", load_settings().get("use_dxvk_hud") is False)

print("== 2. DXVK_HUD=fps (лёгкий) ==")
with mock.patch.object(state, "USE_DXVK_HUD", True, create=True):
    env = prefix.get_wine_env(use_dxvk=False)
check("DXVK_HUD=fps", env.get("DXVK_HUD") == "fps")

print("== 3. maxfps включает счётчик, off возвращает ==")
cmd_maxfps("")
check("maxfps: use_dxvk_hud True", load_settings().get("use_dxvk_hud") is True)
cmd_maxfps("off")
check("off: use_dxvk_hud возвращён", load_settings().get("use_dxvk_hud") is False)

print("== 4. hud status: MangoHud включён, но не найден ==")
s = load_settings()
s["use_mangohud"] = True
save_settings(s)
apply_settings()
buf = io.StringIO()
with mock.patch.object(mh, "detect_mangohud", return_value=None), redirect_stdout(buf):
    mh.cmd_hud("status")
check("честно: оверлей не появится", "не появится" in buf.getvalue())
s["use_mangohud"] = False
save_settings(s)
apply_settings()

print("== 5. обёртка mangohud в команде запуска ==")
with mock.patch.object(state, "USE_MANGOHUD", True, create=True), \
     mock.patch.object(state, "USE_GAMESCOPE", False, create=True), \
     mock.patch("modules.mangohud.detect_mangohud", return_value="/x/mangohud"):
    cmd = launcher._build_cmd(exe, use_gm=False)
check("бинарь mangohud -> обёртка", cmd[0] == "/x/mangohud")
with mock.patch.object(state, "USE_MANGOHUD", True, create=True), \
     mock.patch.object(state, "USE_GAMESCOPE", False, create=True), \
     mock.patch("modules.mangohud.detect_mangohud", return_value="/x/libMangoHud.so"):
    cmd2 = launcher._build_cmd(exe, use_gm=False)
check("только lib -> без обёртки", cmd2[0] != "/x/libMangoHud.so")

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ HUD ПРОЙДЕНЫ")
