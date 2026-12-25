"""Goldberg Steam-эмулятор: авто-скачивание официального релиза → steam_api.dll у игры.

Команда `steamfix` больше НИЧЕГО не требует вручную: модуль сам качает
официальный релиз Detanup01/gbe_fork (GitHub, через gh-зеркала), а при
недоступности GitHub — запасной оригинальный Goldberg с GitLab. Распаковка
собственным 7z-ридером (modules/sevenz.py, чистая stdlib) или zipfile.
Рядом с .exe кладутся steam_api.dll/steam_api64.dll (+ steamclient при
наличии) с бэкапом оригиналов; AppID определяется автоматически.
Целостность: CRC32 из архива + PE-заголовок (MZ/PE и разрядность машины).
Только официальные источники (GitHub-релиз / GitLab), без файлопомоек.
"""
import io
import json
import os
import re
import shutil
import struct
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from modules import debug
from modules.colors import ok, info, warn, err, hint
from modules.config import WINE_DIR, WINE_PREFIX, make_github_mirrors
from modules.download import download_file, open_checked, github_asset_sha256

GOLDBERG_API = "https://api.github.com/repos/Detanup01/gbe_fork/releases/latest"
GOLDBERG_PIN_URL = ("https://github.com/Detanup01/gbe_fork/releases/download/"
                    "release-2026_09_27/emu-win-release-vs22.7z")
# Запасной источник: оригинальный Goldberg на GitLab (часто доступен, когда
# GitHub и его зеркала заблокированы). Отдаёт .zip с теми же steam_api.dll.
GOLDBERG_GITLAB_API = ("https://gitlab.com/api/v4/projects/"
                       "Mr_Goldberg%2Fgoldberg_emulator/releases")
GOLDBERG_DIR = WINE_DIR / "goldberg"
_DLLS = ("steam_api.dll", "steam_api64.dll")            # обязательные
_OPT_DLLS = ("steamclient.dll", "steamclient64.dll")    # если есть в архиве
_ALL_DLLS = _DLLS + _OPT_DLLS
_7Z_SIG = b"7z\xbc\xaf\x27\x1c"


def _pick_asset(release):
    """Windows-эмулятор .7z: emu-win-release*, без linux/client/debug."""
    assets = release.get("assets", [])

    def win7z(a):
        n = a.get("name", "").lower()
        return (n.endswith(".7z") and "linux" not in n
                and "client" not in n and "debug" not in n)

    cands = [a for a in assets
             if re.match(r"emu-win-release.*\.7z$", a.get("name", ""), re.I) and win7z(a)]
    if not cands:
        cands = [a for a in assets if win7z(a) and "emu-win" in a.get("name", "").lower()]
    if not cands:
        cands = [a for a in assets if win7z(a)]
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
    for name in _ALL_DLLS:
        p = GOLDBERG_DIR / name
        try:
            if p.is_file() and _valid_pe(p.read_bytes(), name.endswith("64.dll")):
                out[name] = p
        except OSError:
            continue
    return out


def _extract_dlls(data, is_zip):
    """{basename: blob} из архива; экспериментальные сборки приоритетнее."""
    if is_zip:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            pairs = [(n, z.read(n)) for n in z.namelist() if not n.endswith("/")]
    else:
        from modules import sevenz
        ext = sevenz.extract(data, set(_ALL_DLLS), path_filter="experimental")
        if not any(k.replace("\\", "/").rsplit("/", 1)[-1] in _DLLS for k in ext):
            ext = sevenz.extract(data, set(_ALL_DLLS))
        pairs = list(ext.items())
    best = {}
    for full, blob in pairs:
        base = full.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if base not in _ALL_DLLS:
            continue
        rank = ("experimental" not in full.lower(), full.lower())
        if base not in best or rank < best[base][0]:
            best[base] = (rank, blob)
    out = {}
    for base, (_rank, blob) in best.items():
        if _valid_pe(blob, base.endswith("64.dll")):
            out[base] = blob
        else:
            warn(f"Goldberg: {base} не прошёл проверку PE — пропускаю")
    return out


def _gitlab_zip_url():
    try:
        req = urllib.request.Request(GOLDBERG_GITLAB_API,
                                     headers={"User-Agent": "Mozilla/5.0"})
        r = open_checked(req, 15)
        try:
            data = json.loads(r.read(4 * 1024 * 1024).decode("utf-8", "replace"))
        finally:
            r.close()
        for rel in data:
            for link in rel.get("assets", {}).get("links", []):
                if link.get("name", "").lower().endswith(".zip"):
                    return link.get("url")
    except Exception as e:
        debug.dbg_exc(e, "goldberg/gitlab_api")
    return None


def _gitlab_fallback():
    url = _gitlab_zip_url()
    if not url:
        return {}
    info("GitHub недоступен — пробую запасной Goldberg с GitLab")
    zarc = GOLDBERG_DIR / "goldberg_gitlab.zip"
    if not download_file([("GitLab (прямой)", url)], zarc,
                         "Goldberg (GitLab)", min_size_mb=1):
        return {}
    try:
        data = zarc.read_bytes()
        if data[:2] != b"PK":
            warn("Goldberg GitLab: скачанный архив битый — удаляю")
            zarc.unlink(missing_ok=True)
            return {}
        return _extract_dlls(data, is_zip=True)
    except Exception as e:
        debug.dbg_exc(e, "goldberg/gitlab_extract")
        return {}


def download_goldberg():
    """Качает официальный релиз, извлекает steam_api.dll/steam_api64.dll (+steamclient).

    Возвращает {имя: Path} (кэш в ~/wine-portable/goldberg) или {} при неудаче.
    Источник: GitHub gbe_fork (.7z) → запасной GitLab Goldberg (.zip).
    """
    cached = _cached()
    if all(n in cached for n in _DLLS):
        return cached
    try:
        GOLDBERG_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        debug.dbg_exc(e, "goldberg/mkdir")
        return {}
    blobs = {}
    arc = GOLDBERG_DIR / "emu-win.7z"
    url = release_url()
    # SHA-256 релизного ассета из GitHub API (digest). Best-effort: API
    # недоступен -> None; тогда остаются 7z-сигнатура + PE-проверка DLL.
    sha = github_asset_sha256(url)
    if download_file(make_github_mirrors(url), arc, "Goldberg (gbe_fork)",
                     min_size_mb=1, sha256=sha):
        try:
            data = arc.read_bytes()
            if data[:6] == _7Z_SIG:
                blobs = _extract_dlls(data, is_zip=False)
            else:
                warn("Goldberg: скачанный архив битый — удаляю")
                arc.unlink(missing_ok=True)
        except Exception as e:
            debug.dbg_exc(e, "goldberg/extract")
    if not all(n in blobs for n in _DLLS):
        for k, v in _gitlab_fallback().items():
            blobs.setdefault(k, v)
    if not all(n in blobs for n in _DLLS):
        err("Не удалось скачать Goldberg ни с GitHub, ни с GitLab")
        hint("Проверь сеть; зеркала настраиваются в settings.json (gh_proxies)")
        return {}
    out = {}
    for base, blob in blobs.items():
        dest = GOLDBERG_DIR / base
        try:
            dest.write_bytes(blob)
            out[base] = dest
        except OSError as e:
            debug.dbg_exc(e, "goldberg/write")
    if out:
        ok(f"Goldberg скачан и проверен ({', '.join(sorted(out))})")
    return out


def _appid_from_manifest(game_dir):
    """AppID из appmanifest_*.acf Steam в префиксе (по имени папки игры)."""
    steamapps = WINE_PREFIX / "drive_c" / "Program Files (x86)" / "Steam" / "steamapps"
    gname = Path(game_dir).name.lower()
    try:
        for acf in steamapps.glob("appmanifest_*.acf"):
            txt = acf.read_text(encoding="utf-8", errors="replace")
            aid = re.search(r'"appid"\s+"(\d+)"', txt)
            if not aid:
                continue
            inst = re.search(r'"installdir"\s+"([^"]+)"', txt)
            nm = re.search(r'"name"\s+"([^"]+)"', txt)
            for cand in (inst.group(1) if inst else "", nm.group(1) if nm else ""):
                cl = cand.lower()
                if cl and (cl == gname or gname in cl or cl in gname):
                    return aid.group(1)
    except OSError:
        pass
    return None


# ── авто-AppID: обход дерева игры (репаки, переименованные exe/папки) ──
_APPID_MAX_DEPTH = 4            # максимальная глубина обхода подкаталогов
_APPID_MAX_FILES = 4000         # лимит просмотренных файлов (защита от гигантских деревьев)
_APPID_READ_LIMIT = 256 * 1024  # сколько байт читать из файла-кандидата
# ini репак-эмуляторов (ищутся в любом подкаталоге); плюс любые *.ini у корня игры
_REPACK_INIS = {
    "steam_emu.ini", "steam_api.ini", "valve.ini", "codex.ini", "rune.ini",
    "goldbergsteamemu.ini", "smartsteamemu.ini", "lumaemu.ini", "cream_api.ini",
    "ali213.ini", "3dmgame.ini", "skidrow.ini", "reloaded.ini", "plaza.ini",
    "tenoke.ini", "flt.ini", "online-fix.ini",
}
# мусорные имена папок/exe — искать их в Steam бессмысленно
_JUNK_NAMES = {
    "games", "game", "игры", "игра", "downloads", "download", "загрузки", "загрузка",
    "desktop", "рабочий стол", "program files", "program files (x86)", "steamapps",
    "common", "new folder", "новая папка", "temp", "tmp", "test", "redist",
    "_commonredist", "directx", "vcredist",
}


def _clean_appid(raw):
    """Валидный Steam AppID: цифры, > 0, влезает в int32; иначе None."""
    t = (raw or "").strip()
    if t.isdigit() and 0 < int(t) <= 2147483647:
        return str(int(t))
    return None


def _read_text_limited(p, limit=_APPID_READ_LIMIT):
    try:
        with open(p, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def _walk_game_files(game_dir, max_depth=_APPID_MAX_DEPTH, max_files=_APPID_MAX_FILES):
    """Файлы дерева игры с ограничением глубины и количества (без symlink-циклов)."""
    base = Path(game_dir)
    seen = 0
    for root, dirs, files in os.walk(base):
        depth = len(Path(root).relative_to(base).parts)
        if depth >= max_depth:
            dirs[:] = []
        dirs.sort()
        for fn in sorted(files):
            seen += 1
            if seen > max_files:
                return
            yield Path(root) / fn, depth


def _appid_from_game_tree(game_dir):
    """AppID из конфигов в дереве игры: gameinfo.txt → ini репаков →
    steam_appid.txt в любом подкаталоге → appmanifest_*.acf. Первый валидный."""
    base = Path(game_dir)
    gameinfo, inis, appids, acfs = [], [], [], []
    for p, depth in _walk_game_files(base):
        low = p.name.lower()
        if low == "gameinfo.txt":
            gameinfo.append(p)
        elif low == "steam_appid.txt":
            appids.append(p)
        elif low.startswith("appmanifest_") and low.endswith(".acf"):
            acfs.append(p)
        elif low.endswith(".ini") and (depth == 0 or low in _REPACK_INIS):
            inis.append(p)
    for p in gameinfo:
        txt = _read_text_limited(p)
        m = (re.search(r"SteamAppId\s+(\d+)", txt, re.I)
             or re.search(r"\bAppId\s+(\d+)", txt, re.I))
        aid = _clean_appid(m.group(1)) if m else None
        if aid:
            info(f"AppID {aid} из {p.relative_to(base)} (gameinfo)")
            return aid
    for p in inis:
        m = re.search(r"(?im)^\s*app\s*id\s*=\s*(\d+)", _read_text_limited(p))
        aid = _clean_appid(m.group(1)) if m else None
        if aid:
            info(f"AppID {aid} из {p.relative_to(base)} (ini репака)")
            return aid
    for p in appids:
        aid = _clean_appid(_read_text_limited(p, 64))
        if aid:
            info(f"AppID {aid} из {p.relative_to(base)}")
            return aid
    for p in acfs:
        m = re.search(r'"appid"\s+"(\d+)"', _read_text_limited(p), re.I)
        aid = _clean_appid(m.group(1)) if m else None
        if aid:
            info(f"AppID {aid} из {p.relative_to(base)} (appmanifest)")
            return aid
    return None


def _name_variants(name):
    """Имя как есть + очищенный вариант (без тегов (RePack)/[FitGirl], _ и .)."""
    name = (name or "").strip()
    if not name:
        return []
    out = [name]
    cleaned = re.sub(r"[\[\(][^\]\)]*[\]\)]", " ", name)
    cleaned = re.sub(r"[._]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—")
    if cleaned and cleaned != name:
        out.append(cleaned)
    return out


def _name_candidates(game_dir, exe=None):
    """Имена-кандидаты для Steam Store: game из gameinfo.txt → имя папки → exe.stem.

    Мусорные папки (games, downloads, steamapps…) отбрасываются, дубликаты убираются.
    """
    game_dir = Path(game_dir)
    names = []
    for p, _depth in _walk_game_files(game_dir):
        if p.name.lower() == "gameinfo.txt":
            m = re.search(r'(?im)^\s*"?game"?\s+"([^"]+)"', _read_text_limited(p))
            if m:
                names.append(m.group(1))
            break
    names.append(game_dir.name)
    if exe is not None:
        names.append(Path(exe).stem)
    out, seen = [], set()
    for nm in names:
        for cand in _name_variants(nm):
            key = cand.lower()
            if key in seen:
                continue
            seen.add(key)
            if len(cand) < 3 or key in _JUNK_NAMES:
                continue
            out.append(cand)
    return out[:5]


def _appid_from_store(name):
    """Поиск AppID в Steam Store: точное совпадение имени → ближайшее → первое."""
    try:
        q = urllib.parse.quote(name)
        url = f"https://store.steampowered.com/api/storesearch/?term={q}&l=russian&cc=RU"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        r = open_checked(req, 8)
        try:
            data = json.loads(r.read(2 * 1024 * 1024).decode("utf-8", "replace"))
        finally:
            r.close()
        items = [it for it in (data.get("items") or []) if it.get("id")]
        if not items:
            return None
        want = name.strip().lower()
        for it in items:                      # точное совпадение: Portal → 400, не Portal 2
            if str(it.get("name", "")).strip().lower() == want:
                return str(it["id"])
        for it in items:                      # ближайшее: имя начинается с запроса
            if str(it.get("name", "")).strip().lower().startswith(want):
                return str(it["id"])
        return str(items[0]["id"])
    except Exception as e:
        debug.dbg_exc(e, "goldberg/store_search")
    return None


def detect_appid(game_dir, exe=None):
    """Авто-определение AppID без ручных файлов: явные файлы игры → конфиги в
    дереве игры (gameinfo/ini репаков/steam_appid.txt/acf) → appmanifest Steam →
    поиск в Steam по имени игры/папки → 480 (только если ничего не найдено)."""
    game_dir = Path(game_dir)
    for p in (game_dir / "steam_appid.txt", game_dir / "steam_settings" / "steam_appid.txt"):
        try:
            t = p.read_text(encoding="utf-8", errors="replace").strip()
            if t.isdigit():
                info(f"AppID {t} из {p.name}")
                return t
        except OSError:
            continue
    try:
        ini = (game_dir / "steam_settings" / "configs.main.ini").read_text(
            encoding="utf-8", errors="replace")
        m = re.search(r"^\s*appid\s*=\s*(\d+)", ini, re.M)
        if m:
            return m.group(1)
    except OSError:
        pass
    appid = _appid_from_game_tree(game_dir)
    if appid:
        return appid
    appid = _appid_from_manifest(game_dir)
    if appid:
        info(f"AppID {appid} из appmanifest Steam")
        return appid
    for name in _name_candidates(game_dir, exe):
        appid = _appid_from_store(name)
        if appid:
            info(f"AppID {appid} найден в Steam по имени «{name}»")
            return appid
    warn("AppID не определён автоматически — использую 480 (Spacewar)")
    hint("Точный AppID можно вписать в steam_appid.txt рядом с .exe")
    return "480"


def _steam_dll_dirs(game_dir):
    """Подкаталоги с steam_api(64).dll: у UE-игр DLL лежит в Binaries/Win64,
    а не рядом с exe-заглушкой в корне (эмуляторы USNA/online-fix — там же).
    Без замены в этих каталогах игра грузит старый эмулятор, а не Goldberg."""
    base = Path(game_dir)
    dirs = set()
    for p, _depth in _walk_game_files(base):
        if p.name.lower() in _DLLS and p.parent != base:
            dirs.add(p.parent)
    return sorted(dirs)


def _install_dlls_into(target, dlls):
    copied = 0
    for name, src in sorted(dlls.items()):
        dest = target / name
        backup = target / (name + ".steam_orig")
        try:
            if dest.exists() and not backup.exists():
                dest.rename(backup)
                info(f"Оригинал {name} сохранён как {backup.name}")
            shutil.copy2(src, dest)
            copied += 1
        except OSError as e:
            warn(f"Не скопировать {name}: {e}")
    return copied


def _write_appid(target, appid):
    try:
        (target / "steam_appid.txt").write_text(appid + "\n", encoding="utf-8")
        ss = target / "steam_settings"
        ss.mkdir(parents=True, exist_ok=True)
        (ss / "steam_appid.txt").write_text(appid + "\n", encoding="utf-8")
        (ss / "configs.main.ini").write_text(
            f"[general]\nappid={appid}\noffline=1\n", encoding="utf-8")
    except OSError as e:
        debug.dbg_exc(e, "goldberg/appid")


def install_for_exe(exe_path, appid=None):
    """Ставит Goldberg рядом с .exe: DLL + бэкап оригиналов + steam_appid.txt.
    Также заменяет steam_api*.dll в подкаталогах дерева игры (Binaries/Win64
    и т.п.) — иначе игра с exe-заглушкой в корне грузит старый эмулятор (USNA).

    Возвращает число скопированных DLL (0 — если Goldberg не скачался).
    Полностью автоматически: ничего вручную скачивать не нужно.
    """
    exe = Path(exe_path)
    game = exe.parent
    dlls = download_goldberg()
    if not dlls:
        return 0
    if appid is None:
        appid = detect_appid(game, exe)
    targets = [game] + _steam_dll_dirs(game)
    copied = 0
    for target in targets:
        copied += _install_dlls_into(target, dlls)
        _write_appid(target, appid)
    if len(targets) > 1:
        info(f"steam_api заменён и в подкаталогах: {len(targets) - 1} "
             "(DLL вне корня игры — USNA/online-fix/UE-структура)")
    return copied


def has_emulator(game_dir):
    """Эмулятор уже стоит рядом с игрой: steam_appid.txt / steam_settings /
    бэкапы *.steam_orig. Если True — ничего повторно не качаем."""
    game = Path(game_dir)
    try:
        if (game / "steam_appid.txt").exists():
            return True
        if (game / "steam_settings").is_dir():
            return True
        for _p in game.glob("*.steam_orig"):
            return True
    except OSError:
        pass
    return False
