#!/usr/bin/env python3
"""Этап 1: VKD3D-Proton (D3D12) — зеркала, реестр, установка, zstd-распаковка.

Без сети: subprocess мокается (reg add/query). Стиль test_autofix_modules.py.
"""
import io
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_vk_")
os.environ["WI_FAKE_HOME"] = "1"

import modules.config as cfg          # noqa: E402
from modules import wine              # noqa: E402
from modules import prefix            # noqa: E402
from modules import net               # noqa: E402
import modules.ui as ui               # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="vk_"))

print("== 1. Зеркала VKD3D-Proton ==")
m = cfg.make_vkd3d_mirrors(cfg.VKD3D_VERSION)
check("зеркала непустые", len(m) > 0)
check("ассет vkd3d-proton", all("vkd3d-proton" in u for _, u in m))
check("есть .tar.zst (новые релизы)", any(u.endswith(".tar.zst") for _, u in m))
check("есть .tar.gz (старые релизы)", any(u.endswith(".tar.gz") for _, u in m))
check("есть gh-прокси", any("ghfast.top" in u for _, u in m))
check("VKD3D_DIR определён", hasattr(cfg, "VKD3D_DIR"))

print("== 2. Реестр: активация + честная проверка ==")
reg_out = ("HKEY_CURRENT_USER\\Software\\Wine\\DllOverrides\n"
           "    d3d12    REG_SZ    native\n"
           "    d3d12core    REG_SZ    native\n")
fake_wine = tmp / "wine.AppImage"
fake_wine.write_bytes(b"#!/bin/sh\n")
fake_wine.chmod(0o755)
pref = tmp / "prefix"
(pref / "drive_c" / "windows" / "system32").mkdir(parents=True)
(pref / "drive_c" / "windows" / "syswow64").mkdir(parents=True)
vk_dir = tmp / "vkd3d"
(vk_dir / "x64").mkdir(parents=True)
(vk_dir / "x86").mkdir(parents=True)
for sub in ("x64", "x86"):
    (vk_dir / sub / "d3d12.dll").write_bytes(b"VKD3D" + b"x" * 200000)
    (vk_dir / sub / "d3d12core.dll").write_bytes(b"VKD3D" + b"x" * 200000)


def _reg_run(cmd, **kw):
    if "query" in cmd:
        return subprocess.CompletedProcess(cmd, 0, stdout=reg_out, stderr="")
    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


with mock.patch.object(wine, "WINE_BIN", fake_wine), \
     mock.patch.object(wine.subprocess, "run", side_effect=_reg_run):
    check("vkd3d_registry_active: reg query подтверждает",
          wine.vkd3d_registry_active(pref, fake_wine))
with mock.patch.object(wine, "WINE_BIN", fake_wine), \
     mock.patch.object(wine.subprocess, "run", side_effect=_reg_run) as mr:
    wine._vkd3d_registry_activate(pref, fake_wine)
    calls = [c.args[0] for c in mr.call_args_list]
    check("reg add вызван для d3d12", any("add" in c and "d3d12" in c for c in calls))
    check("reg add вызван для d3d12core", any("add" in c and "d3d12core" in c for c in calls))
    check("reg add пишет DllOverrides=native",
          any("DllOverrides" in " ".join(c) and "native" in c for c in calls))
with mock.patch.object(wine, "WINE_BIN", fake_wine), \
     mock.patch.object(wine.subprocess, "run",
                       return_value=subprocess.CompletedProcess([], 0, stdout="пусто", stderr="")):
    check("vkd3d_registry_active: без native -> False",
          not wine.vkd3d_registry_active(pref, fake_wine))

print("== 3. install_vkd3d_to_wine ==")
orig_pp = prefix.get_prefix_path
prefix.get_prefix_path = lambda exe_path=None: pref
try:
    with mock.patch.object(wine, "WINE_BIN", fake_wine), \
         mock.patch.object(wine, "VKD3D_DIR", vk_dir), \
         mock.patch.object(wine.subprocess, "run", side_effect=_reg_run):
        check("install_vkd3d_to_wine -> True (реестр подтверждён)",
              wine.install_vkd3d_to_wine() is True)
        check("d3d12.dll в system32",
              (pref / "drive_c" / "windows" / "system32" / "d3d12.dll").exists())
        check("d3d12core.dll в syswow64",
              (pref / "drive_c" / "windows" / "syswow64" / "d3d12core.dll").exists())
        check("маркер .vkd3d_installed записан", (pref / ".vkd3d_installed").exists())
    (pref / ".vkd3d_installed").unlink()
    with mock.patch.object(wine, "WINE_BIN", fake_wine), \
         mock.patch.object(wine, "VKD3D_DIR", vk_dir), \
         mock.patch.object(wine.subprocess, "run",
                           return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")):
        check("install: реестр не подтверждён -> False",
              wine.install_vkd3d_to_wine() is False)
finally:
    prefix.get_prefix_path = orig_pp

print("== 4. vkd3d_active ==")
check("vkd3d_active: файлы (wine нет) -> True",
      wine.vkd3d_active(pref, tmp / "no-wine"))
with mock.patch.object(wine.subprocess, "run",
                       return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")):
    check("vkd3d_active: wine есть, реестр пуст -> False",
          not wine.vkd3d_active(pref, fake_wine))

print("== 5. zstd-распаковка (ctypes libzstd) ==")
try:
    import ctypes
    lib = ctypes.CDLL("libzstd.so.1")
    lib.ZSTD_compressBound.restype = ctypes.c_size_t
    lib.ZSTD_compressBound.argtypes = [ctypes.c_size_t]
    lib.ZSTD_compress.restype = ctypes.c_size_t
    lib.ZSTD_compress.argtypes = [ctypes.c_void_p, ctypes.c_size_t,
                                  ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    lib.ZSTD_isError.restype = ctypes.c_uint
    lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
    # собираем маленький tar в памяти
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        data = b"hello vkd3d\n" * 100
        ti = tarfile.TarInfo("vkd3d-proton-9.9/x64/d3d12.dll")
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
    tar_bytes = buf.getvalue()
    bound = lib.ZSTD_compressBound(len(tar_bytes))
    out = ctypes.create_string_buffer(bound)
    csize = lib.ZSTD_compress(out, bound, tar_bytes, len(tar_bytes), 3)
    check("ZSTD_compress без ошибки", not lib.ZSTD_isError(csize))
    zst = tmp / "test.tar.zst"
    zst.write_bytes(out.raw[:csize])
    dest = tmp / "extracted"
    net.extract_archive_auto(zst, dest)
    extracted = dest / "vkd3d-proton-9.9" / "x64" / "d3d12.dll"
    check("extract_archive_auto: .tar.zst распакован", extracted.exists())
    check("содержимое совпадает", extracted.exists() and extracted.read_bytes() == data)
    check("zstd-магия распознана", zst.read_bytes()[:4] == net.ZSTD_MAGIC)
except OSError:
    print("  OK  (libzstd.so.1 недоступен — пропуск zstd-проверки)")

print("== 6. Регистрация команды ==")
check("vkd3d в EXPECTED_COMMANDS", "vkd3d" in cfg.EXPECTED_COMMANDS)
check("vkd3d в COMMAND_REGISTRY", "vkd3d" in ui.COMMAND_REGISTRY)
check("d3d12 алиас -> vkd3d", ui.COMMAND_REGISTRY.get("d3d12") is not None)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ VKD3D ПРОЙДЕНЫ")
