"""Gamescope + FSR: больше FPS на слабом GPU (рендер ниже родного -> апскейл).

Portable без root: системный gamescope или AppImage (pkgforge-dev/gamescope-
AppImage — работает на любом дистрибутиве, включая старые, без FUSE).
Если не найден и не скачался — честно сообщаем + админ-команда, запуск НЕ
блокируем. FSR: -w/-h (рендер) < -W/-H (вывод), -F fsr -U fsr --sharpness.
"""
import os
import shutil
import subprocess
from modules import debug
from modules.colors import warn
from modules.config import (GAMESCOPE_APPIMAGE, GAMESCOPE_OWNER, GAMESCOPE_REPO,
                            make_github_mirrors)


def admin_hint():
    return ("gamescope не найден. Админ-команда: sudo dnf install gamescope "
            "(РЕД ОС/RHEL) — или portable AppImage качается автоматически")


def _latest_asset_url():
    """API: последний релиз gamescope-AppImage -> URL x86_64 AppImage (или None)."""
    import json
    import urllib.request
    from modules.download import open_checked, _gh_token
    api = f"https://api.github.com/repos/{GAMESCOPE_OWNER}/{GAMESCOPE_REPO}/releases/latest"
    headers = {"User-Agent": "wine-installer", "Accept": "application/vnd.github+json"}
    tok = _gh_token()
    if tok:
        headers["Authorization"] = f"token {tok}"
    try:
        req = urllib.request.Request(api, headers=headers)
        with open_checked(req, 20) as r:
            data = json.loads(r.read(4 * 1024 * 1024).decode("utf-8", "replace"))
        for a in data.get("assets", []):
            n = a.get("name", "")
            if n.endswith("x86_64.AppImage") and not n.endswith(".zsync"):
                return a.get("browser_download_url")
    except Exception as e:
        debug.dbg_exc(e, "gamescope/latest-asset")
    return None


def download_gamescope(silent=False):
    """Качает portable gamescope AppImage (best-effort). Путь или None."""
    if GAMESCOPE_APPIMAGE.exists():
        return str(GAMESCOPE_APPIMAGE)
    url = _latest_asset_url()
    if not url:
        if not silent:
            warn("gamescope: не получить ссылку на AppImage (сеть/api)")
        return None
    from modules.download import download_file, github_asset_sha256
    mirrors = make_github_mirrors(url)
    if download_file(mirrors, GAMESCOPE_APPIMAGE, "gamescope (portable)",
                     min_size_mb=20, silent=silent, sha256=github_asset_sha256(url)):
        try:
            GAMESCOPE_APPIMAGE.chmod(0o755)
        except OSError:
            pass
        return str(GAMESCOPE_APPIMAGE)
    return None


def find_gamescope():
    """Системный gamescope или portable AppImage. None если нет."""
    exe = shutil.which("gamescope")
    if exe:
        return exe
    try:
        if GAMESCOPE_APPIMAGE.exists() and os.access(GAMESCOPE_APPIMAGE, os.X_OK):
            return str(GAMESCOPE_APPIMAGE)
    except Exception as e:
        debug.dbg_exc(e, "gamescope/find")
    return None


def build_wrapper(base_cmd, fsr=False, sharpness=5, tearing=False):
    """Флаги gamescope: FSR-апскейл 720p->1080p при fsr, иначе просто 1080p.

    tearing=True (профиль maxfps) добавляет --immediate-flips — только если
    сборка gamescope его знает (supports_flag), иначе игра не стартует.

    FSR включается фильтром -F fsr (gamescope: -F/--filter). Флага -U в
    gamescope НЕТ (проверено по src/main.cpp) — не используем, иначе
    gamescope падает с invalid option и игра не стартует.
    """
    if fsr:
        flags = ["-w", "1280", "-h", "720", "-W", "1920", "-H", "1080",
                 "-F", "fsr", "--sharpness", str(sharpness), "-f"]
    else:
        flags = ["-W", "1920", "-H", "1080", "-f"]
    if tearing:
        # maxfps: не ждать развёртку и на стороне композитора gamescope,
        # иначе dxvk.conf-овский vsync-off упрётся в его вертикальную синхронизацию.
        flags.append("--immediate-flips")
    return flags + ["--"] + list(base_cmd)


_flag_cache = {}


def supports_flag(exe, flag="--immediate-flips"):
    """Знает ли эта сборка gamescope флаг (проверка по --help, кэш на путь).

    Старые gamescope падают с «invalid option» на неизвестном флаге, поэтому
    добавляем --immediate-flips только когда он реально есть в --help.
    Нет бинаря/таймаут/ошибка — False (консервативно, запуск не ломаем).
    """
    if not exe:
        return False
    key = (str(exe), flag)
    if key in _flag_cache:
        return _flag_cache[key]
    res = False
    try:
        r = subprocess.run([str(exe), "--help"], capture_output=True,
                           text=True, timeout=15)
        res = flag in ((r.stdout or "") + (r.stderr or ""))
    except Exception as e:
        debug.dbg_exc(e, "gamescope/supports_flag")
    _flag_cache[key] = res
    return res
