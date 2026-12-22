"""Торрент-клиент: нативный qBittorrent (по умолчанию) и uTorrent через Wine.

По умолчанию — НАТИВНЫЙ qBittorrent без Wine: поиск в PATH, затем
portable-сборка (официальный AppImage с GitHub проекта qBittorrent).
Wine ради торрента не скачивается и не используется.

Опционально (torrent utorrent) — uTorrent 2.2.1 build 25302, последняя
версия без рекламы/майнера. exe качается ТОЛЬКО из GitHub Releases этого
репозитория и проверяется по закреплённому SHA-256 оригинала; сторонние
файлопомойки не используются принципиально. Нет ассета в релизе — печатаем
инструкцию, как владельцу его туда положить, и ничего не качаем.
"""
import json
import shutil
import urllib.parse
import urllib.request
from pathlib import Path

from modules import debug
from modules.colors import ok, info, warn, err, hint
from modules.config import (
    TORRENT_DIR, WINE_BIN,
    QBITTORRENT_URL, QBITTORRENT_APPIMAGE, QBITTORRENT_MIN_SIZE_MB,
    UTORRENT_OWNER, UTORRENT_REPO, UTORRENT_TAG, UTORRENT_ASSET,
    UTORRENT_SHA256, UTORRENT_SIZE, make_github_mirrors,
)
from modules.download import download_file, open_checked, github_asset_sha256
from modules.hash_utils import verify_sha256


def find_qbittorrent():
    """Нативный qBittorrent: PATH, затем portable в TORRENT_DIR (Path|None)."""
    exe = shutil.which("qbittorrent")
    if exe:
        return Path(exe)
    candidates = []
    try:
        if TORRENT_DIR.is_dir():
            candidates += sorted(TORRENT_DIR.glob("qbittorrent*.AppImage"),
                                 key=lambda p: p.stat().st_mtime, reverse=True)
            candidates.append(TORRENT_DIR / "squashfs-root" / "AppRun")
            candidates.append(TORRENT_DIR / "qbittorrent")
    except OSError as e:
        debug.dbg_exc(e, "torrent/find")
    for p in candidates:
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def _download_qbittorrent():
    """Portable AppImage с официального GitHub qBittorrent (без Wine)."""
    try:
        TORRENT_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        debug.dbg_exc(e, "torrent/mkdir")
        err(f"Не создать папку {TORRENT_DIR}: {e}")
        return None
    dest = TORRENT_DIR / QBITTORRENT_APPIMAGE
    info("Скачиваю портативный qBittorrent — официальный AppImage (~110 МБ)...")
    mirrors = make_github_mirrors(QBITTORRENT_URL) + [("GitHub (прямой)", QBITTORRENT_URL)]
    sha = github_asset_sha256(QBITTORRENT_URL)
    if not download_file(mirrors, dest, "qBittorrent (AppImage)",
                         min_size_mb=QBITTORRENT_MIN_SIZE_MB, sha256=sha):
        err("Портативный qBittorrent не скачался")
        hint("Поставь пакетом: sudo apt install qbittorrent (или пакет своего дистрибутива)")
        return None
    try:
        dest.chmod(0o755)
    except OSError as e:
        debug.dbg_exc(e, "torrent/chmod")
    ok("Портативный qBittorrent готов")
    return dest


def _launch_native(path):
    """Запуск через общий launcher: движок native, Wine не участвует."""
    from modules.launcher import launch
    from modules import torrent_fix
    info("qBittorrent — нативный Linux-клиент: Wine не нужен и не скачивается")
    # Самопочинка ПЕРЕД стартом: вежливо гасим зависший старый клиент,
    # сбрасываем мёртвую привязку/прокси и лечим снимки возобновления.
    try:
        torrent_fix.graceful_stop_tracked()
        torrent_fix.selfheal("start")
    except Exception as e:
        debug.dbg_exc(e, "torrent/selfheal")
    launch(path, engine="native")
    return True


def _own_release_url(url):
    """URL ведёт строго в GitHub Releases ЭТОГО репозитория?"""
    base = f"https://github.com/{UTORRENT_OWNER}/{UTORRENT_REPO}/releases/download/"
    return (url or "").startswith(base)


def _pick_utorrent_asset(release):
    """URL нашего ассета из JSON релиза (или None). Чужие URL не берём."""
    for a in (release or {}).get("assets", []):
        url = a.get("browser_download_url", "")
        if a.get("name") == UTORRENT_ASSET and _own_release_url(url):
            return url
    return None


def _utorrent_release_asset():
    """Ассет uTorrent из GitHub Releases этого репозитория (или None)."""
    api = (f"https://api.github.com/repos/{UTORRENT_OWNER}/{UTORRENT_REPO}"
           f"/releases/tags/{urllib.parse.quote(UTORRENT_TAG)}")
    try:
        req = urllib.request.Request(api, headers={
            "User-Agent": "wine-installer", "Accept": "application/vnd.github+json"})
        with open_checked(req, 30) as r:
            release = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        debug.dbg_exc(e, "torrent/release-api")
        return None
    return _pick_utorrent_asset(release)


def _print_upload_instructions():
    """Как владельцу положить оригинальный exe в GitHub-релиз (один раз)."""
    warn(f"В GitHub-релизах {UTORRENT_OWNER}/{UTORRENT_REPO} нет ассета {UTORRENT_ASSET}.")
    print("  Со сторонних сайтов файл не скачивается принципиально. Как положить (один раз):")
    print(f"  1. Возьми оригинальный uTorrent 2.2.1 build 25302 ({UTORRENT_SIZE} байт) и проверь:")
    print(f"     sha256sum utorrent.exe  →  {UTORRENT_SHA256}")
    print(f"  2. GitHub → Releases → «Draft a new release» → тег {UTORRENT_TAG}")
    print(f"  3. Приложи файл под именем {UTORRENT_ASSET} → «Publish release».")
    hint("После этого «torrent utorrent» скачает его сам — только из нашего релиза.")


def _ensure_utorrent_exe():
    """Кэш или скачивание из нашего релиза; проверка SHA-256. Path|None."""
    dest = TORRENT_DIR / UTORRENT_ASSET
    if dest.is_file():
        good, _ = verify_sha256(dest, UTORRENT_SHA256)
        if good:
            return dest
        warn("Кэш uTorrent не прошёл проверку SHA-256 — удаляю, качаю заново")
        try:
            dest.unlink()
        except OSError as e:
            debug.dbg_exc(e, "torrent/unlink")
            return None
    url = _utorrent_release_asset()
    if not url:
        _print_upload_instructions()
        return None
    try:
        TORRENT_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        debug.dbg_exc(e, "torrent/mkdir")
        return None
    info(f"Скачиваю uTorrent 2.2.1 из нашего GitHub-релиза ({UTORRENT_TAG})...")
    mirrors = make_github_mirrors(url) + [("GitHub (прямой)", url)]
    if not download_file(mirrors, dest, "uTorrent 2.2.1 (наш релиз)", min_size_mb=0):
        err("Не удалось скачать uTorrent из нашего релиза — повтори позже")
        return None
    good, actual = verify_sha256(dest, UTORRENT_SHA256)
    if not good:
        err(f"SHA-256 не совпал ({actual or 'файл не читается'}) — удаляю: подмена или порча")
        try:
            dest.unlink()
        except OSError as e:
            debug.dbg_exc(e, "torrent/unlink")
        return None
    ok("SHA-256 совпал с оригиналом — файл подлинный")
    return dest


def _portable_marker(exe):
    """Пустой settings.dat рядом с exe → uTorrent хранит настройки рядом (portable)."""
    dat = exe.parent / "settings.dat"
    try:
        if not dat.exists():
            dat.touch()
            ok("Портативный режим: создан пустой settings.dat рядом с exe")
        return True
    except OSError as e:
        debug.dbg_exc(e, "torrent/settings.dat")
        warn("Не создать settings.dat — настройки уйдут в профиль Wine")
        return False


def _cmd_utorrent():
    info("uTorrent 2.2.1 build 25302 — последняя версия без рекламы/майнера (через Wine)")
    if not WINE_BIN.exists():
        warn("Wine ещё не скачан — запусти лаунчер обычным путём (Wine качается при старте)")
        hint("Совсем без Wine: torrent — нативный qBittorrent")
        return False
    exe = _ensure_utorrent_exe()
    if exe is None:
        return False
    _portable_marker(exe)
    from modules.launcher import launch
    launch(exe)  # Wine-движок launcher'а: smooth_env/esync/fsync применятся сами
    return True


def cmd_torrent(arg=""):
    """torrent — нативный qBittorrent; torrent utorrent — uTorrent 2.2.1 через Wine."""
    arg = (arg or "").strip().lower()
    if arg in ("utorrent", "ut", "юторрент", "ют", "µtorrent"):
        return _cmd_utorrent()
    if arg and arg not in ("qb", "qbit", "qbittorrent", "нативный"):
        warn(f"Не понял аргумент: {arg}")
        hint("torrent — нативный qBittorrent; torrent utorrent — uTorrent 2.2.1 через Wine")
        return False
    exe = find_qbittorrent()
    if exe is None:
        info("Нативный qBittorrent не найден (ни в PATH, ни portable).")
        hint("Проще всего пакетом: sudo apt install qbittorrent (или пакет своего дистрибутива)")
        try:
            ans = input("Скачать портативный AppImage с официального GitHub (~110 МБ)? [y/N]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            return False
        if ans not in ("y", "yes", "д", "да"):
            hint("Хорошо. Поставь qbittorrent и повтори: torrent")
            return False
        exe = _download_qbittorrent()
        if exe is None:
            return False
    return _launch_native(exe)
