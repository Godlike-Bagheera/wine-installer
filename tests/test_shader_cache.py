#!/usr/bin/env python3
"""Постоянный per-game кэш шейдеров DXVK: у каждой игры свой каталог,
повторный запуск той же игры попадает в тот же каталог (без фризов)."""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_shcache_")

from modules import smooth, state  # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="shcache_"))
a = tmp / "JoJo ASBR.exe"
a.write_bytes(b"MZ")
b = tmp / "Другая Игра.exe"
b.write_bytes(b"MZ")

smooth.get_wine_env = lambda use_dxvk=True, exe_path=None: {"WINEPREFIX": str(tmp)}
smooth.detect_gpus = lambda: []
state.USE_DXVK_GPLASYNC = False

with mock.patch.object(smooth.vulkan_probe, "vulkan_env_prepare", return_value=({}, {})), \
     mock.patch.object(smooth, "kernel_fsync", return_value=False):
    ea1 = smooth.smooth_env(exe_path=a)
    ea2 = smooth.smooth_env(exe_path=a)
    eb = smooth.smooth_env(exe_path=b)
    en = smooth.smooth_env()

pa = ea1.get("DXVK_STATE_CACHE_PATH", "")
pb = eb.get("DXVK_STATE_CACHE_PATH", "")
check("кэш под wine-smooth", "wine-smooth" in pa)
check("повтор той же игры — тот же каталог", pa == ea2.get("DXVK_STATE_CACHE_PATH"))
check("разные игры — разные каталоги", pa != pb)
check("каталог игры A создан", Path(pa).is_dir())
check("каталог игры B создан", Path(pb).is_dir())
check("кириллица/пробелы не ломают путь", Path(pb).is_dir())
check("exe_path=None — общий каталог dxvk", en.get("DXVK_STATE_CACHE_PATH", "").endswith("dxvk"))
check("DXVK_STATE_CACHE=1 (кэш включён)", ea1.get("DXVK_STATE_CACHE") == "1")

if fails:
    print(f"\nПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("\nВСЕ ПРОВЕРКИ ШЕЙДЕР-КЭША ПРОЙДЕНЫ")
