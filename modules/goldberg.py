"""Goldberg Steam-эмулятор: официальный релиз gbe_fork → steam_api.dll у игры.

Релизы Detanup01/gbe_fork выкладывают Windows-сборки в .7z — распаковываем
собственным минимальным 7z-ридером (modules/sevenz.py, чистая stdlib).
Качаем через gh-зеркала (как весь проект). Целостность: CRC32 из архива +
PE-заголовок (MZ/PE и разрядность машины). Только официальный GitHub-релиз,
никаких сторонних файлопомоек.
"""
import json
import re
import struct
import urllib.request
from modules import debug
from modules.colors import ok, warn
from modules.config import WINE_DIR, make_github_mirrors
from modules.download import download_file, open_checked

GOLDBERG_API = "https://api.github.com/repos/Detanup01/gbe_fork/releases/latest"
GOLDBERG_PIN_URL = ("https://github.com/Detanup01/gbe_fork/releases/download/"
                    "release-2026_09_27/emu-win-release-vs22.7z")
GOLDBERG_DIR = WINE_DIR / "goldberg"
_DLLS = ("steam_api.dll", "steam_api64.dll")


def _pick_asset(release):
    cands = [a for a in release.get("assets", [])
             if re.match(r"emu-win-release.*\.7z$", a.get("name", ""), re.I)]
    if not cands:
        return None
    cands.sort(key=lambda a: ("vs22" not in a["name"].lower(), a["name"]))
    return cands[0].get("browser_download_url")


def release_url():
    """URL ассета: свежий релиз через API, иначе пинованный проверенный."""
    try:
        req = urllib.request.Request(GOLDBERG_API, headers={
            "User-Agent": "Mozilla/5.0", "Accept": "application/vnd.github+json"})
        r = open_checked(req, 15)
        try:
            data = json.loads(r.read(4 * 1024 * 1024).decode("utf-8", "replace"))
        finally:
            r.close()
        u = _pick_asset(data)
        if u:
            return u
    except Exception as e:
        debug.dbg_exc(e, "goldberg/api")
    return GOLDBERG_PIN_URL


def _valid_pe(blob, want64):
    """MZ + PE-сигнатура + машина i386 (0x14c) / AMD64 (0x8664)."""
    if len(blob) < 0x100 or blob[:2] != b"MZ":
        return False
    try:
        off = struct.unpack("<I", blob[0x3c:0x40])[0]
        if blob[off:off + 4] != b"PE\x00\x00":
            return False
        machine = struct.unpack("<H", blob[off + 4:off + 6])[0]
    except struct.error:
        return False
    return machine == (0x8664 if want64 else 0x14c)


def _cached():
    out = {}
    for name in _DLLS:
        p = GOLDBERG_DIR / name
        try:
            if p.is_file() and _valid_pe(p.read_bytes(), name.endswith("64.dll")):
                out[name] = p
        except OSError:
            continue
    return out


def download_goldberg():
    """Качает официальный релиз, извлекает regular steam_api.dll/steam_api64.dll.

    Возвращает {имя: Path} (кэш в ~/wine-portable/goldberg) или {} при неудаче.
    """
    cached = _cached()
    if len(cached) == len(_DLLS):
        return cached
    from modules import sevenz
    try:
        GOLDBERG_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        debug.dbg_exc(e, "goldberg/mkdir")
        return {}
    arc = GOLDBERG_DIR / "emu-win.7z"
    url = release_url()
    if not download_file(make_github_mirrors(url), arc, "Goldberg (gbe_fork)", min_size_mb=1):
        return {}
    try:
        data = arc.read_bytes()
        found = sevenz.extract(data, set(_DLLS), path_filter="regular")
        if len(found) < len(_DLLS):
            found = sevenz.extract(data, set(_DLLS))
    except Exception as e:
        debug.dbg_exc(e, "goldberg/extract")
        return {}
    out = {}
    for full, blob in sorted(found.items(), key=lambda kv: "regular" not in kv[0].lower()):
        base = full.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if base not in _DLLS:
            continue
        if not _valid_pe(blob, base.endswith("64.dll")):
            warn(f"Goldberg: {base} не прошёл проверку PE — пропускаю")
            continue
        dest = GOLDBERG_DIR / base
        try:
            dest.write_bytes(blob)
            out[base] = dest
        except OSError as e:
            debug.dbg_exc(e, "goldberg/write")
    if out:
        ok(f"Goldberg скачан и проверен ({', '.join(sorted(out))})")
    return out
