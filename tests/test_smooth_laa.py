#!/usr/bin/env python3
"""Этап 3: антифриз — GPL/кэш шейдеров + LAA для 32-бит (env-проверки)."""
import os
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_laa_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import smooth, state   # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


def build_pe(machine, dlls):
    pe32plus = (machine == 0x8664)
    magic = 0x20B if pe32plus else 0x10B
    size_opt = 240 if pe32plus else 224
    e_lfanew = 0x40
    sec_va, sec_raw = 0x1000, 0x200
    names_off = (len(dlls) + 1) * 20
    names = b""
    rvas = []
    for d in dlls:
        rvas.append(sec_va + names_off + len(names))
        names += d.encode() + b"\x00"
    sec = bytearray(names_off + len(names))
    for i in range(len(dlls)):
        struct.pack_into("<IIIII", sec, i * 20, 0, 0, 0, rvas[i], 0)
    sec[names_off:names_off + len(names)] = names
    opt = bytearray(size_opt)
    struct.pack_into("<H", opt, 0, magic)
    dd_off = 112 if pe32plus else 96
    struct.pack_into("<II", opt, dd_off + 8, sec_va, len(sec))
    sh = struct.pack("<8sIIII", b".idata", len(sec), sec_va, len(sec), sec_raw) + b"\x00" * 16
    coff = struct.pack("<HHIIIHH", machine, 1, 0, 0, 0, size_opt, 0)
    buf = bytearray(sec_raw + len(sec))
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, e_lfanew)
    buf[e_lfanew:e_lfanew + 4] = b"PE\x00\x00"
    off = e_lfanew + 4
    buf[off:off + 20] = coff
    off += 20
    buf[off:off + size_opt] = opt
    off += size_opt
    buf[off:off + 40] = sh
    buf[sec_raw:sec_raw + len(sec)] = sec
    return bytes(buf)


tmp = Path(tempfile.mkdtemp(prefix="laa_"))
exe32 = tmp / "old32.exe"
exe32.write_bytes(build_pe(0x14C, ["d3d9.dll"]))
exe64 = tmp / "new64.exe"
exe64.write_bytes(build_pe(0x8664, ["d3d11.dll"]))
notpe = tmp / "bad.exe"
notpe.write_bytes(b"not a pe" * 20)

smooth.get_wine_env = lambda use_dxvk=True, exe_path=None: {"WINEPREFIX": str(tmp)}
smooth.detect_gpus = lambda: [("nvidia", "GTX 1660")]

print("== 1. LAA по разрядности ==")
state.USE_DXVK_GPLASYNC = False
e32 = smooth.smooth_env(exe_path=exe32)
check("32-бит -> WINE_LARGE_ADDRESS_AWARE=1", e32.get("WINE_LARGE_ADDRESS_AWARE") == "1")
e64 = smooth.smooth_env(exe_path=exe64)
check("64-бит -> без LAA", "WINE_LARGE_ADDRESS_AWARE" not in e64)
ebad = smooth.smooth_env(exe_path=notpe)
check("не-PE -> без LAA (fallback)", "WINE_LARGE_ADDRESS_AWARE" not in ebad)
e_none = smooth.smooth_env()
check("exe_path=None -> без LAA", "WINE_LARGE_ADDRESS_AWARE" not in e_none)

print("== 2. Кэш шейдеров + GPL ==")
check("DXVK_STATE_CACHE_PATH задан", "wine-smooth" in e32.get("DXVK_STATE_CACHE_PATH", ""))
check("DXVK_STATE_CACHE=1", e32.get("DXVK_STATE_CACHE") == "1")
check("DXVK_CONFIG_FILE задан", bool(e32.get("DXVK_CONFIG_FILE")))
conf = Path(e32["DXVK_CONFIG_FILE"])
check("dxvk.conf существует", conf.exists())
check("dxvk.conf содержит GPL", "enableGraphicsPipelineLibrary" in conf.read_text())
check("DXVK_CONFIG inline GPL", "enableGraphicsPipelineLibrary" in e32.get("DXVK_CONFIG", ""))
# идемпотентность: повтор не ломает
c1 = conf.read_text()
smooth.smooth_env(exe_path=exe32)
check("dxvk.conf идемпотентен", conf.read_text() == c1)

print("== 3. gplasync-переключатель ==")
state.USE_DXVK_GPLASYNC = False
check("gplasync выкл -> без DXVK_ASYNC", "DXVK_ASYNC" not in smooth.smooth_env(exe_path=exe32))
state.USE_DXVK_GPLASYNC = True
check("gplasync вкл -> DXVK_ASYNC=1", smooth.smooth_env(exe_path=exe32).get("DXVK_ASYNC") == "1")
state.USE_DXVK_GPLASYNC = False

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ АНТИФРИЗ (GPL/LAA) ПРОЙДЕНЫ")
