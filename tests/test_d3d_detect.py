#!/usr/bin/env python3
"""Этап 2: авто-определение D3D по импортам PE (универсально, без Wine)."""
import os
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_d3d_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import d3d_detect as dd   # noqa: E402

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
    desc_count = len(dlls) + 1
    names_off = desc_count * 20
    names = b""
    name_rvas = []
    for d in dlls:
        name_rvas.append(sec_va + names_off + len(names))
        names += d.encode() + b"\x00"
    sec = bytearray(names_off + len(names))
    for i in range(len(dlls)):
        struct.pack_into("<IIIII", sec, i * 20, 0, 0, 0, name_rvas[i], 0)
    sec[names_off:names_off + len(names)] = names
    sec_size = len(sec)
    opt = bytearray(size_opt)
    struct.pack_into("<H", opt, 0, magic)
    dd_off = 112 if pe32plus else 96
    struct.pack_into("<II", opt, dd_off + 8, sec_va, sec_size)
    sh = struct.pack("<8sIIII", b".idata", sec_size, sec_va, sec_size, sec_raw) + b"\x00" * 16
    coff = struct.pack("<HHIIIHH", machine, 1, 0, 0, 0, size_opt, 0)
    buf = bytearray(sec_raw + sec_size)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, e_lfanew)
    buf[e_lfanew:e_lfanew + 4] = b"PE\x00\x00"
    off = e_lfanew + 4
    buf[off:off + 20] = coff
    off += 20
    buf[off:off + size_opt] = opt
    off += size_opt
    buf[off:off + 40] = sh
    buf[sec_raw:sec_raw + sec_size] = sec
    return bytes(buf)


tmp = Path(tempfile.mkdtemp(prefix="d3d_"))

print("== 1. PE32+ (64-bit) с d3d11.dll и d3d12.dll ==")
exe64 = tmp / "game64.exe"
exe64.write_bytes(build_pe(0x8664, ["d3d11.dll", "d3d12.dll", "kernel32.dll"]))
r = dd.detect(exe64)
check("ok=True", r["ok"] is True)
check("bits=64", r["bits"] == 64)
check("d3d11 найден", "d3d11" in r["imports"])
check("d3d12 найден", "d3d12" in r["imports"])
check("kernel32 не считается D3D", "kernel32" not in r["imports"])
check("needs_vkd3d (d3d12)", dd.needs_vkd3d(r["imports"]))
check("needs_dxvk (d3d11)", dd.needs_dxvk(r["imports"]))

print("== 2. PE32 (32-bit) с d3d9.dll ==")
exe32 = tmp / "game32.exe"
exe32.write_bytes(build_pe(0x14C, ["d3d9.dll", "dxgi.dll"]))
r32 = dd.detect(exe32)
check("ok=True", r32["ok"] is True)
check("bits=32", r32["bits"] == 32)
check("d3d9 найден", "d3d9" in r32["imports"])
check("dxgi найден", "dxgi" in r32["imports"])
check("needs_dxvk", dd.needs_dxvk(r32["imports"]))
check("не needs_vkd3d", not dd.needs_vkd3d(r32["imports"]))

print("== 3. Регистр имён / суффиксы ==")
exe = tmp / "case.exe"
exe.write_bytes(build_pe(0x8664, ["D3D12.DLL", "d3d9_43.dll", "d3d10core.dll"]))
rc = dd.detect(exe)
check("D3D12.DLL -> d3d12", "d3d12" in rc["imports"])
check("d3d9_43.dll -> d3d9", "d3d9" in rc["imports"])
check("d3d10core.dll -> d3d10", "d3d10" in rc["imports"])

print("== 4. Fallback: не-PE / битый файл ==")
bad = tmp / "notpe.exe"
bad.write_bytes(b"This is not a PE file at all" * 10)
rb = dd.detect(bad)
check("не-PE -> ok=False", rb["ok"] is False)
check("не-PE -> bits=None", rb["bits"] is None)
check("не-PE -> imports пуст", not rb["imports"])
missing = dd.detect(tmp / "no-such-file.exe")
check("нет файла -> ok=False", missing["ok"] is False)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ D3D-DETECT ПРОЙДЕНЫ")
