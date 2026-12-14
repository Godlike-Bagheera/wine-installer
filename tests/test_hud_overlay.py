#!/usr/bin/env python3
"""HUD: DXVK_HUD=fps в SAFE и maxfps; portable libMangoHud.so -> LD_PRELOAD/VK-слой;
бинарь-обёртка не дублируется; нет оверлея — честно."""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_hud_")

from modules import mangohud as mh, prefix, state, smooth  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="hud_"))
lib = tmp / "libMangoHud.so"; lib.write_bytes(b"\x7fELF")

print("== 1. overlay_env: бинарь -> пусто (обёртка сама) ==")
check("бинарь mangohud -> {}", mh.overlay_env("/usr/bin/mangohud") == {})
check("None -> {}", mh.overlay_env(None) == {})

print("== 2. portable .so -> LD_PRELOAD + LD_LIBRARY_PATH ==")
e = mh.overlay_env(str(lib))
check("LD_PRELOAD на lib", e.get("LD_PRELOAD") == str(lib))
check("LD_LIBRARY_PATH на каталог", e.get("LD_LIBRARY_PATH") == str(tmp))
check("без json -> VK-слой не навязан", "VK_INSTANCE_LAYERS" not in e)

print("== 3. dlsym-вариант предпочтительнее ==")
dlsym = tmp / "libMangoHud_dlsym.so"; dlsym.write_bytes(b"\x7fELF")
e2 = mh.overlay_env(str(lib))
check("LD_PRELOAD на dlsym", e2.get("LD_PRELOAD") == str(dlsym))

print("== 4. MangoHud.json рядом -> Vulkan-слой ==")
(tmp / "MangoHud.json").write_text("{}")
e3 = mh.overlay_env(str(lib))
check("VK_LAYER_PATH", e3.get("VK_LAYER_PATH") == str(tmp))
check("VK_INSTANCE_LAYERS", e3.get("VK_INSTANCE_LAYERS") == "VK_LAYER_MANGOHUD_overlay")

print("== 5. get_wine_env подключает portable-оверлей ==")
with mock.patch.object(state, "USE_MANGOHUD", True, create=True), \
     mock.patch.object(state, "USE_DXVK_HUD", False, create=True), \
     mock.patch.object(mh, "detect_mangohud", return_value=str(lib)), \
     mock.patch.object(mh, "ensure_config"):
    env = prefix.get_wine_env(use_dxvk=False)
check("MANGOHUD=1", env.get("MANGOHUD") == "1")
check("LD_PRELOAD подключён", str(lib) in env.get("LD_PRELOAD", "") or str(dlsym) in env.get("LD_PRELOAD", ""))

print("== 6. DXVK_HUD=fps в SAFE и maxfps ==")
with mock.patch.object(state, "USE_DXVK_HUD", True, create=True), \
     mock.patch.object(state, "USE_MANGOHUD", False, create=True), \
     mock.patch.object(smooth, "maxfps_active", return_value=False), \
     mock.patch.object(smooth, "vulkan_probe") as vp:
    vp.vulkan_env_prepare.return_value = ({}, {})
    env_safe = smooth.smooth_env(use_dxvk=False)
check("SAFE: DXVK_HUD=fps", env_safe.get("DXVK_HUD") == "fps")
with mock.patch.object(state, "USE_DXVK_HUD", True, create=True), \
     mock.patch.object(state, "USE_MANGOHUD", False, create=True), \
     mock.patch.object(smooth, "maxfps_active", return_value=True), \
     mock.patch.object(smooth, "vulkan_probe") as vp:
    vp.vulkan_env_prepare.return_value = ({}, {})
    env_max = smooth.smooth_env(use_dxvk=False)
check("maxfps: DXVK_HUD=fps", env_max.get("DXVK_HUD") == "fps")

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ HUD-ОВЕРЛЕЯ ПРОЙДЕНЫ")
