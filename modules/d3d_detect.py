"""Авто-определение D3D-версии по импортам .exe (чистый Python, без Wine).

Универсально: любая игра/репак. Парсим PE (DOS e_lfanew -> PE signature ->
optional header magic 0x10b/0x20b -> data directory import table ->
IMAGE_IMPORT_DESCRIPTOR -> имена DLL). Возвращаем множество нормализованных
{d3d9, d3d10, d3d11, d3d12, dxgi} и разрядность (machine 0x14c=32 / 0x8664=64).

Любая ошибка парсинга -> ok=False, imports пуст, bits=None: вызывающий
(launcher) тогда ставит и DXVK, и VKD3D (безопасный fallback). Никакой
привязки к конкретной игре.
"""
import struct
from pathlib import Path

_D3D_PREFIXES = ("d3d9", "d3d10", "d3d11", "d3d12", "dxgi")
_MAX_IMPORTS = 4096


def _norm_dll(name):
    """d3d11.dll / D3D11.DLL / d3d9_43.dll -> d3d9/d3d10/d3d11/d3d12/dxgi."""
    n = name.lower().strip()
    if n.endswith(".dll"):
        n = n[:-4]
    for p in _D3D_PREFIXES:
        if n.startswith(p):
            return p
    return None


def _read_cstr(data, off, limit=256):
    if off < 0 or off >= len(data):
        return ""
    end = data.find(b"\x00", off, off + limit)
    if end < 0:
        end = min(off + limit, len(data))
    try:
        return data[off:end].decode("ascii", "replace")
    except Exception:
        return ""


def parse_pe(path):
    """(imports:set, bits:int|None, ok:bool). Безопасно при любой ошибке."""
    imports = set()
    bits = None
    try:
        with open(path, "rb") as f:
            head = f.read(0x40)
            if len(head) < 0x40 or head[:2] != b"MZ":
                return imports, bits, False
            e_lfanew = struct.unpack_from("<I", head, 0x3C)[0]
            if e_lfanew <= 0 or e_lfanew > 64 * 1024 * 1024:
                return imports, bits, False
            f.seek(e_lfanew)
            if f.read(4) != b"PE\x00\x00":
                return imports, bits, False
            coff = f.read(20)
            if len(coff) < 20:
                return imports, bits, False
            machine, nsect, _ts, _sym, _nsym, size_opt, _chars = \
                struct.unpack("<HHIIIHH", coff)
            if machine == 0x14C:
                bits = 32
            elif machine == 0x8664:
                bits = 64
            opt = f.read(size_opt)
            if len(opt) < 2:
                return imports, bits, False
            magic = struct.unpack_from("<H", opt, 0)[0]
            if magic == 0x10B:
                dd_off = 96
                if bits is None:
                    bits = 32
            elif magic == 0x20B:
                dd_off = 112
                if bits is None:
                    bits = 64
            else:
                return imports, bits, False
            imp_off = dd_off + 8
            if len(opt) < imp_off + 8:
                return imports, bits, True
            imp_rva, _imp_size = struct.unpack_from("<II", opt, imp_off)
            f.seek(e_lfanew + 24 + size_opt)
            sect_raw = f.read(40 * nsect)
            sections = []
            for i in range(nsect):
                base = i * 40
                if base + 40 > len(sect_raw):
                    break
                (_name, vsize, vaddr, rawsize, rawptr) = \
                    struct.unpack_from("<8sIIII", sect_raw, base)
                sections.append((vaddr, max(vsize, rawsize), rawptr))

            def rva2off(rva):
                for vaddr, vsize, rawptr in sections:
                    if vaddr <= rva < vaddr + vsize:
                        return rawptr + (rva - vaddr)
                return None

            if not imp_rva:
                return imports, bits, True
            off = rva2off(imp_rva)
            if off is None:
                return imports, bits, True
            f.seek(off)
            blob = f.read(256 * 1024)
            for i in range(_MAX_IMPORTS):
                base = i * 20
                if base + 20 > len(blob):
                    break
                (_oft, _ts, _fc, name_rva, _ft) = \
                    struct.unpack_from("<IIIII", blob, base)
                if name_rva == 0 and _oft == 0 and _ft == 0:
                    break
                if not name_rva:
                    continue
                noff = rva2off(name_rva)
                if noff is None:
                    continue
                f.seek(noff)
                name = _read_cstr(f.read(256), 0)
                norm = _norm_dll(name)
                if norm:
                    imports.add(norm)
        return imports, bits, True
    except Exception:
        return imports, bits, False


def detect(path):
    """dict: imports (set), bits (32/64/None), ok (bool)."""
    imports, bits, ok = parse_pe(path)
    return {"imports": imports, "bits": bits, "ok": ok}


def needs_dxvk(imports):
    return bool(imports & {"d3d9", "d3d10", "d3d11", "dxgi"})


def needs_vkd3d(imports):
    return "d3d12" in imports
