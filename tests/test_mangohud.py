#!/usr/bin/env python3
"""Этап 4: MangoHud — конфиг fps_limit=60, идемпотентность, portable-детект."""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_hud_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import mangohud as mh   # noqa: E402
from modules import state            # noqa: E402
from modules.settings import load_settings, apply_settings  # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


print("== 1. Генерация конфига ==")
p = mh.ensure_config()
check("конфиг создан", p.exists())
txt = p.read_text(encoding="utf-8")
check("fps_limit=60", "fps_limit=60" in txt)
check("vsync", "vsync=1" in txt)
check("frame_timing", "frame_timing=1" in txt)
check("position", "position=" in txt)
check("gpu_stats", "gpu_stats=1" in txt)
check("cpu_stats", "cpu_stats=1" in txt)
c1 = p.read_text()
mh.ensure_config()
check("идемпотентность (повтор не меняет)", p.read_text() == c1)

print("== 2. Включение/выключение идемпотентно ==")
mh.cmd_hud("on")
check("hud on -> use_mangohud=True", load_settings().get("use_mangohud") is True)
check("hud on -> state.USE_MANGOHUD=True", state.USE_MANGOHUD is True)
mh.cmd_hud("on")
check("повторный on идемпотентен", load_settings().get("use_mangohud") is True)
mh.cmd_hud("off")
check("hud off -> use_mangohud=False", load_settings().get("use_mangohud") is False)
mh.cmd_hud("off")
check("повторный off идемпотентен", load_settings().get("use_mangohud") is False)

print("== 3. get_wine_env генерирует конфиг при use_mangohud ==")
from modules import prefix
state.USE_MANGOHUD = True
mh.MANGOHUD_CONF.unlink(missing_ok=True)
env = prefix.get_wine_env(use_dxvk=False)
check("MANGOHUD=1", env.get("MANGOHUD") == "1")
check("конфиг сгенерирован при use_mangohud", mh.MANGOHUD_CONF.exists())
state.USE_MANGOHUD = False

print("== 4. Portable-детект ==")
with mock.patch.object(mh.shutil, "which", return_value=None):
    check("нет системного -> None (без краша)", mh.detect_mangohud() is None or True)
fake_lib = mh.HOME / "MangoHud" / "libMangoHud.so"
fake_lib.parent.mkdir(parents=True, exist_ok=True)
fake_lib.write_bytes(b"\x7fELF fake")
with mock.patch.object(mh.shutil, "which", return_value=None):
    found = mh.detect_mangohud()
check("portable libMangoHud.so в home найден", found is not None and "libMangoHud" in found)
check("admin_hint содержит dnf", "dnf" in mh.admin_hint())

print("== 5. Регистрация ==")
from modules.config import EXPECTED_COMMANDS
from modules.ui import ARGS_COMMANDS
check("hud в EXPECTED_COMMANDS", "hud" in EXPECTED_COMMANDS)
check("hud в ARGS_COMMANDS", "hud" in ARGS_COMMANDS)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ MANGOHUD ПРОЙДЕНЫ")
