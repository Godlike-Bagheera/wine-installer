#!/usr/bin/env python3
# Бутстрап: неблокирующий, идемпотентный, сеть-вердикт; ctypes-проба Vulkan.
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_bs_")

from modules import bootstrap, config, prefix, vulkan_probe  # noqa: E402
import modules.wine as wine_mod  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="bs_"))
wine_bin = tmp / "wine"
dxvk_dir = tmp / "dxvk"
vkd3d_dir = tmp / "vkd3d"


def cfg():
    return [mock.patch.object(config, "WINE_BIN", wine_bin),
            mock.patch.object(config, "DXVK_DIR", dxvk_dir),
            mock.patch.object(config, "VKD3D_DIR", vkd3d_dir)]


print("== 1. мёртвая сеть: не блокирует, закачки пропущены ==")
with mock.patch.object(bootstrap, "_network_ok", return_value=False), \
     mock.patch.object(wine_mod, "download_wine", side_effect=AssertionError("нет сети")) as dw, \
     mock.patch.object(wine_mod, "download_dxvk", side_effect=AssertionError("нет сети")), \
     mock.patch.object(wine_mod, "download_vkd3d", side_effect=AssertionError("нет сети")):
    for m in cfg():
        m.start()
    res = bootstrap.run_bootstrap()
    for m in cfg():
        m.stop()
check("сеть False", res["net"] is False)
check("закачки не вызывались", not dw.called)
check("failed непустой", len(res["failed"]) == 3)

print("== 2. сеть есть, компоненты отсутствуют -> скачаны ==")
with mock.patch.object(bootstrap, "_network_ok", return_value=True), \
     mock.patch.object(wine_mod, "download_wine", return_value=True) as dw, \
     mock.patch.object(wine_mod, "download_dxvk", return_value=True), \
     mock.patch.object(wine_mod, "download_vkd3d", return_value=True):
    ms = cfg()
    for m in ms:
        m.start()
    res = bootstrap.run_bootstrap()
    for m in ms:
        m.stop()
check("всё скачано", res["ready"] == ["Wine", "DXVK", "VKD3D"] and dw.called)

print("== 3. идемпотентность: всё на месте -> без закачек ==")
wine_bin.write_text("#!/bin/sh\n")
wine_bin.chmod(0o755)
(dxvk_dir / "x64").mkdir(parents=True, exist_ok=True)
vkd3d_dir.mkdir(parents=True, exist_ok=True)
with mock.patch.object(bootstrap, "_network_ok", return_value=True), \
     mock.patch.object(wine_mod, "download_wine", side_effect=AssertionError("не должен качать")) as dw, \
     mock.patch.object(wine_mod, "download_dxvk", side_effect=AssertionError("не должен качать")), \
     mock.patch.object(wine_mod, "download_vkd3d", side_effect=AssertionError("не должен качать")):
    ms = cfg()
    for m in ms:
        m.start()
    res = bootstrap.run_bootstrap()
    for m in ms:
        m.stop()
check("повтор без закачек", res["ready"] == ["Wine", "DXVK", "VKD3D"] and not dw.called)

print("== 4. регистрация bootstrap ==")
from modules.config import EXPECTED_COMMANDS
from modules import help as hm, ui
check("bootstrap в EXPECTED_COMMANDS", "bootstrap" in EXPECTED_COMMANDS)
check("bootstrap в COMMAND_HELP", "bootstrap" in hm.COMMAND_HELP)
check("bootstrap в реестре", "bootstrap" in ui.COMMAND_REGISTRY or "bootstrap" in ui.ARGS_COMMANDS)

print("== 5. ctypes-проба Vulkan как фолбэк ==")
for attr in ("_cache", "_summary"):
    if hasattr(prefix.vulkan_ok, attr):
        delattr(prefix.vulkan_ok, attr)
prefix.vulkan_api_version._probe_done = False
with mock.patch.object(prefix.shutil, "which", return_value=None), \
     mock.patch.object(prefix, "nvidia_driver_version", return_value=None), \
     mock.patch.object(vulkan_probe, "vulkan_probe", return_value={"gpus": [{"api": (1, 2, 0)}]}), \
     mock.patch.object(vulkan_probe, "probe_best_api", return_value=(1, 2)):
    v = prefix.vulkan_api_version()
check("проба дала (1,2)", v == (1, 2))
prefix.vulkan_api_version._probe_done = False

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ БУТСТРАПА ПРОЙДЕНЫ")
