# =====================================================================
# ⚠️  ПРАВИЛО БЕЗОПАСНОСТИ — ЧИТАЙ ПЕРЕД ПРАВКАМИ (для людей и ИИ):
# ЗАПРЕЩЕНО добавлять в код токены, пароли, ключи и любые секреты,
# а также код, который ищет / читает / создаёт файлы с токенами на диске.
# Такая логика удалена из проекта НАМЕРЕННО — не возвращай её и аналоги.
# Авторизация — только через настройки пользователя (заполняет он сам).
# Полные правила для ИИ: AGENTS.md в корне. Гард: tests/test_wiboot.py.
# =====================================================================

"""Все константы и пути. Никакой логики — только данные."""
import os
import re
import json
import zipfile
from pathlib import Path

# ВАЖНО: modules.debug импортирует из этого модуля DEBUG_LOG/LOG_DIR,
# поэтому верхнеуровневый `from modules import debug` здесь вызвал бы
# циклический импорт. Локальный импорт внутри except — намеренный.
# NOTE: keep this comment in sync if the import layout changes (CI marker v2).


# Прокси-зеркала GitHub (порядок = приоритет).
# Базовые значения; пользователь может переопределить список зеркал в
# settings.json без правки кода (см. gh_proxies()).
# Проверено живыми запросами (окт. 2026): ghfast.top / ghproxy.net /
# gh.llkk.cc отдают 200; gh-proxy.com отдаёт 403 на release-ассеты — оставлен
# в конце списка как резерв (пользователь может переопределить через
# settings.json "gh_proxies").
_GH_PROXIES = [
    ("ghfast.top",   "https://ghfast.top/"),
    ("ghproxy.net",  "https://ghproxy.net/"),
    ("gh.llkk.cc",   "https://gh.llkk.cc/"),
    ("gh-proxy.com", "https://gh-proxy.com/"),
]

# Файл настроек известен здесь заранее (config не импортирует settings.py,
# но умеет читать из него безопасные user-overrides). Реальный путь —
# WINE_DIR/settings.json (см. ниже); на время чтения overrides используется
# угаданный HOME, а после определения HOME путь пересчитывается.
SETTINGS_FILE = Path.home() / "wine-portable" / "settings.json"


def _user_settings():
    """Кэш settings.json для user-overrides (обновляется при save_settings).

    Назначение: ротация прокси-ключей без правки кода — достаточно поменять
    "gh_proxies" или "log_keep_days" в ~/wine-portable/settings.json.
    Любая ошибка файла — тихий откат к дефолтам.
    """
    if not getattr(_user_settings, "_loaded", False):
        data = {}
        try:
            if SETTINGS_FILE.exists():
                raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data = raw
        except Exception:
            data = {}
        _user_settings._data = data
        _user_settings._loaded = True
    return _user_settings._data


def reload_user_settings():
    """Сброс кэша overrides (вызывается из settings.save_settings)."""
    _user_settings._loaded = False


def gh_proxies():
    """Список GitHub-прокси с учётом overrides из settings.json.

    Формат override: ["https://proxy1/", ...] или
    [["имя", "https://proxy1/"], ...]. Пустой/битый список -> дефолт.
    """
    raw = _user_settings().get("gh_proxies")
    if not isinstance(raw, list) or not raw:
        return list(_GH_PROXIES)
    out = []
    for item in raw:
        if isinstance(item, str) and item.startswith("http"):
            m = re.match(r"https?://([^/]+)", item)
            out.append((m.group(1), item if item.endswith("/") else item + "/"))
        elif (isinstance(item, (list, tuple)) and len(item) == 2
              and all(isinstance(x, str) for x in item)):
            out.append((item[0], item[1]))
    return out or list(_GH_PROXIES)


def make_repo_archive_mirrors(owner_repo, ref="main", fmt="tar.gz"):
    """Зеркала архива РЕПОЗИТОРИЯ (selfupdate и любые repo-файлы).

    Цепочка для сетей РФ: codeload.github.com (обычно жив) -> github.com
    /archive (прямой) -> gh-прокси поверх обоих. Раньше selfupdate звал
    make_github_mirrors() для /archive/... — тот умеет только /releases/
    и возвращал []: «Не удалось скачать Обновление лаунчера» на любой ОС.
    """
    gh = f"https://github.com/{owner_repo}/archive/{ref}.{fmt}"
    cl = f"https://codeload.github.com/{owner_repo}/{fmt}/{ref}"
    out = [("codeload.github.com", cl), ("GitHub (архив)", gh)]
    out += [(name, prefix + cl) for name, prefix in gh_proxies()]
    out += [(name + " (archive)", prefix + gh) for name, prefix in gh_proxies()]
    return out


def make_raw_file_mirrors(owner, repo, branch, path):
    """Единая цепочка для ОДНОГО файла репозитория (winetricks и др.).

    gh-прокси поверх raw (проверены живыми в РФ) -> github.com/raw
    (редирект на raw, но сам github.com обычно жив) -> jsdelivr -> raw
    напрямую. HTML-заглушки провайдера отбраковывает download_file.
    """
    raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"
    ghraw = f"https://github.com/{owner}/{repo}/raw/{branch}/{path}"
    jsd = f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{branch}/{path}"
    out = [(name, prefix + raw) for name, prefix in gh_proxies()]
    out += [("github.com (raw-редирект)", ghraw), ("jsdelivr", jsd),
            ("raw.githubusercontent.com", raw)]
    return out



# ---------- ПУТИ ----------


def _resolve_home():
    """Определяет домашнюю папку надёжным способом.

    Path.home() берёт переменную окружения HOME, которая может указывать
    на несуществующий путь (например, /nonexistent у системных пользователей).
    Сначала пробуем HOME из окружения, затем passwd-запись пользователя —
    в ход идёт только реально существующая директория.

    Исключение: WI_FAKE_HOME=1 (используется тестами). Тогда HOME берётся
    строго из переменной окружения, без фолбэка на passwd-запись: иначе под
    root при битом/несуществующем HOME фолбек вернул бы реальный /root и
    тесты начали бы трогать ~/.minecraft настоящего пользователя.
    """
    env_home = Path.home()
    if os.environ.get("WI_FAKE_HOME") == "1":
        return env_home
    if env_home.is_dir():
        return env_home
    try:
        import pwd
        pw_dir = Path(pwd.getpwuid(os.getuid()).pw_dir)
        if pw_dir.is_dir():
            return pw_dir
    except Exception as e:
        # локальный импорт — иначе циклический импорт config <-> debug
        from modules import debug
        debug.dbg_exc(e, "config")
    return env_home


HOME = _resolve_home()
# Корень репозитория (папка, куда попадает проект через `git clone`; рядом
# лежат wine.py и, например, локальный .mrpack сборки — офлайн-переопределение).
REPO_ROOT = Path(__file__).resolve().parent.parent
WINE_DIR = HOME / "wine-portable"
LOG_DIR = WINE_DIR / "logs"
DEBUG_LOG = LOG_DIR / "debug.log"

BIN_DIR = WINE_DIR / "bin"
GAMES_DIR = HOME / "games"
PRISM_DIR = HOME / "prism"
JAVA_DIR = HOME / "java"
SHORTCUTS_DIR = WINE_DIR / "shortcuts"
PREFIXES_DIR = WINE_DIR / "prefixes"
DEFAULT_PREFIX = WINE_DIR / "prefix"
WINE_PREFIX = DEFAULT_PREFIX              # backward-compat алиас

HISTORY_FILE = WINE_DIR / "history.json"
CACHE_FILE = WINE_DIR / ".mirror_cache"
# SETTINGS_FILE уже был объявлен в начале файла (для user-overrides) —
# пересчитываем на надёжный HOME и сбрасываем кэш, чтобы overrides
# перечитались с правильного пути.
SETTINGS_FILE = WINE_DIR / "settings.json"
reload_user_settings()

WINE_BIN = WINE_DIR / "wine.AppImage"
# Альтернативная сборка Wine (staging) — фоллбэк при page fault в stable WOW64.
WINE_ALT_BIN = WINE_DIR / "wine-staging.AppImage"
RUNEXE = WINE_DIR / "runexe"
DXVK_DIR = WINE_DIR / "dxvk"
# Per-game legacy-ветка (Vulkan 1.1/1.2): отдельный кэш, чтобы 1.10.3 и 2.x
# сосуществовали и игра с legacy не ломала префиксы остальных игр.
DXVK_LEGACY_DIR = WINE_DIR / "dxvk-legacy"
# Portable gamescope (AppImage, работает на любом дистрибутиве, без FUSE/root).
GAMESCOPE_APPIMAGE = WINE_DIR / "gamescope.AppImage"
GAMESCOPE_OWNER = "pkgforge-dev"
GAMESCOPE_REPO = "gamescope-AppImage"
WINETRICKS_BIN = BIN_DIR / "winetricks"
ARIA2C_BIN = BIN_DIR / "aria2c"

DESKTOP_DIRS = [HOME / "Рабочий стол", HOME / "Desktop"]

# Приоритетные папки для поиска .exe.
PRIORITY_DIRS = [
    HOME / "Загрузки", HOME / "Downloads",
    HOME / "Рабочий стол", HOME / "Desktop",
    HOME / "games", HOME / "Игры",
    WINE_PREFIX / "drive_c",
]

EXCLUDE_DIRS = {
    ".wine", ".wine-appimage-stable", "wine-portable", ".cache", ".local", ".config",
    ".mozilla", ".thunderbird", ".steam", ".var", ".npm",
    ".cargo", ".rustup", ".dotnet", ".gradle", ".m2",
    "node_modules", ".git", "__pycache__", "venv", ".venv",
    "snap", "flatpak", "Trash", ".Trash", ".Trash-1000",
    ".thumbnails", "target", "build", "dist",
}

SUPPORTED_EXT = (".exe", ".lnk", ".msi")

# ---------- НАСТРОЙКИ ЗАГРУЗКИ / ПОВЕДЕНИЯ (runtime-флаги) ----------
# Дефолты; реальные значения берёт settings.apply_settings() из
# settings.json (DEFAULT_SETTINGS ниже), а носителями в рантайме служат
# флаги modules/state.py. Константы здесь — только стартовые значения.
MIN_SPEED_KB = 30
SPEED_TEST_SECONDS = 10
CONNECT_TIMEOUT = 60
SPEED_CHECK_MIN_MB = 50
SLOW_MODE_AFTER = 2

AUTO_FIX = True
MAX_RETRIES = 3
OK_RUN_SECONDS = 60
CRASH_SHOW_LOG_SECONDS = 25

MIN_WINETRICKS_SIZE = 100 * 1024
MIN_ARIA2C_SIZE = 500 * 1024

DXVK_OVERRIDES = "d3d11,dxgi,d3d9,d3d10core=n,b"
# D3D12/D3D12Core — VKD3D-Proton (native). Добавляется к DXVK-оверрайдам,
# когда VKD3D установлен; для не-D3D12 игр безвредно.
VKD3D_OVERRIDES = "d3d12,d3d12core=n,b"

USE_PER_GAME_PREFIX = False
USE_DXVK_HUD = False
USE_MANGOHUD = False
USE_GAMESCOPE = False
USE_TTS_NOTIFY = False
LOG_KEEP_DAYS = 30

CURRENT_VERSION = "2.6"

# Все пользовательские опции — отсюда; меню `settings` и state.* их читают.
DEFAULT_SETTINGS = {
    "quiet_mode": False,
    "use_gamemode": False,
    "debug_mode": False,
    "use_dxvk_hud": False,
    "use_dxvk_gplasync": False,
    "use_mangohud": False,
    "use_gamescope": False,
    "use_gamescope_fsr": False,
    "maxfps_mode": "",
    "use_tts_notify": False,
    "use_per_game_prefix": False,
    "log_keep_days": 30,
    "autofix_games": True,
    "mc_prefetch_assets": True,
    "mc_prefetch_libs": True,
    # Прокси для всех загрузок (http://host:port) — применяется к env.
    "proxy": "",
    # GitHub-токен ТОЛЬКО из этого файла (chmod 600 при непустом значении);
    # в коде/репозитории токенов нет. Нужен лишь для api.github.com fallback.
    "gh_token": "",
}

# ---------- КОМАНДЫ ----------
EXPECTED_COMMANDS = [
    "help", "exit", "minecraft", "download", "fonts", "steamfix",
    "gamemode", "history", "log", "quiet", "reset", "dxvk", "vkd3d",
    "desktop", "vulkan", "settings", "bin", "verify", "update",
    "debug", "debugreport", "install-java",
    "fo", "optpacks", "optifine", "prism", "legacy",
    "export", "gpu-temp", "freegames",
    "worlds", "saveworlds", "loadworlds",
    "gamestatus", "stopgame", "waitgame", "games", "shaders",
    "fo-autofix", "mc-doctor", "autofix",
    "selfupdate", "cleanup", "mc-server", "netcheck",
    "smooth", "game-doctor",
    "torrent",
    "hud",
    "maxfps",
    "fix",
    "bootstrap",
    "doctor",
]

# ---------- SYSTEM TRUSTSTORE ДЛЯ JAVA ----------
# Java использует свой cacerts в $JAVA_HOME/lib/security/, и русские
# корневые сертификаты (Минцифры) туда не попадают. Системные CA лежат
# в /etc/pki/... (RHEL-семейство) или /etc/ssl/... (Debian-семейство).
# Перебираем по порядку — берём первый существующий и достаточно большой.
SYSTEM_TRUSTSTORE_PATHS = [
    "/etc/pki/ca-trust/extracted/java/cacerts",   # Red OS / RHEL / Fedora
    "/etc/ssl/certs/java/cacerts",                # Debian / Ubuntu / Arch
    "/var/lib/ca-certificates/java-cacerts",      # openSUSE
    "/usr/lib/jvm/java-17-openjdk/lib/security/cacerts",
    "/usr/lib/jvm/java-11-openjdk/lib/security/cacerts",
    "/usr/lib/jvm/java-8-openjdk/lib/security/cacerts",
]

# Пароль системного cacerts от update-ca-trust
SYSTEM_TRUSTSTORE_PASSWORD = "changeit"

# ---------- ЗЕРКАЛА ----------
WINE_MIRRORS = [
    ("ghfast.top",       "https://ghfast.top/https://github.com/mmtrt/WINE_AppImage/releases/download/continuous-stable/wine-stable_11.0-x86_64.AppImage"),
    ("ghproxy.net",      "https://ghproxy.net/https://github.com/mmtrt/WINE_AppImage/releases/download/continuous-stable/wine-stable_11.0-x86_64.AppImage"),
    ("gh-proxy.com",     "https://gh-proxy.com/https://github.com/mmtrt/WINE_AppImage/releases/download/continuous-stable/wine-stable_11.0-x86_64.AppImage"),
    ("ghproxy.cc",       "https://ghproxy.cc/https://github.com/mmtrt/WINE_AppImage/releases/download/continuous-stable/wine-stable_11.0-x86_64.AppImage"),
    ("gh.llkk.cc",       "https://gh.llkk.cc/https://github.com/mmtrt/WINE_AppImage/releases/download/continuous-stable/wine-stable_11.0-x86_64.AppImage"),
    ("GitHub (прямой)",  "https://github.com/mmtrt/WINE_AppImage/releases/download/continuous-stable/wine-stable_11.0-x86_64.AppImage"),
]

# Wine Staging (continuous-staging) — автофикс wine_alt при unhandled page fault.
WINE_ALT_MIRRORS = [
    ("ghfast.top",       "https://ghfast.top/https://github.com/mmtrt/WINE_AppImage/releases/download/continuous-staging/wine-staging_11.21-x86_64.AppImage"),
    ("ghproxy.net",      "https://ghproxy.net/https://github.com/mmtrt/WINE_AppImage/releases/download/continuous-staging/wine-staging_11.21-x86_64.AppImage"),
    ("GitHub (прямой)",  "https://github.com/mmtrt/WINE_AppImage/releases/download/continuous-staging/wine-staging_11.21-x86_64.AppImage"),
]

DXVK_VERSIONS = ["v2.4.1", "v2.3.1", "v2.4", "v2.3"]

# DXVK 2.x требует Vulkan 1.3. На старом Mesa (RED OS, Intel iGPU) Vulkan
# есть, но только 1.1/1.2 — для него подходит последняя ветка 1.x (Vulkan 1.1).
DXVK_LEGACY_VERSION = "v1.10.3"

# Единая цепочка raw-файлов: gh-прокси -> github.com/raw -> jsdelivr -> raw.
WINETRICKS_MIRRORS = make_raw_file_mirrors(
    "Winetricks", "winetricks", "master", "src/winetricks")

ARIA2C_MIRRORS = [
    ("ghfast.top",       "https://ghfast.top/https://github.com/P3TERX/aria2-builder/releases/download/1.35.0_2020.09.04/aria2-1.35.0-static-linux-amd64.tar.gz"),
    ("ghproxy.net",      "https://ghproxy.net/https://github.com/P3TERX/aria2-builder/releases/download/1.35.0_2020.09.04/aria2-1.35.0-static-linux-amd64.tar.gz"),
    ("gh-proxy.com",     "https://gh-proxy.com/https://github.com/P3TERX/aria2-builder/releases/download/1.35.0_2020.09.04/aria2-1.35.0-static-linux-amd64.tar.gz"),
    ("gh.llkk.cc",       "https://gh.llkk.cc/https://github.com/P3TERX/aria2-builder/releases/download/1.35.0_2020.09.04/aria2-1.35.0-static-linux-amd64.tar.gz"),
    ("GitHub (P3TERX)",  "https://github.com/P3TERX/aria2-builder/releases/download/1.35.0_2020.09.04/aria2-1.35.0-static-linux-amd64.tar.gz"),
]

JDK_MIRRORS = [
    ("ghfast.top",       "https://ghfast.top/https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.13%2B11/OpenJDK17U-jdk_x64_linux_hotspot_17.0.13_11.tar.gz"),
    ("ghproxy.net",      "https://ghproxy.net/https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.13%2B11/OpenJDK17U-jdk_x64_linux_hotspot_17.0.13_11.tar.gz"),
    ("gh-proxy.com",     "https://gh-proxy.com/https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.13%2B11/OpenJDK17U-jdk_x64_linux_hotspot_17.0.13_11.tar.gz"),
    ("gh.llkk.cc",       "https://gh.llkk.cc/https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.13%2B11/OpenJDK17U-jdk_x64_linux_hotspot_17.0.13_11.tar.gz"),
    ("GitHub (прямой)",  "https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.13%2B11/OpenJDK17U-jdk_x64_linux_hotspot_17.0.13_11.tar.gz"),
]

# Temurin 21 — для Minecraft 1.20.5+ (на Java 17 новые версии крашатся).
JDK21_MIRRORS = [
    ("ghfast.top",       "https://ghfast.top/https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.5%2B11/OpenJDK21U-jdk_x64_linux_hotspot_21.0.5_11.tar.gz"),
    ("ghproxy.net",      "https://ghproxy.net/https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.5%2B11/OpenJDK21U-jdk_x64_linux_hotspot_21.0.5_11.tar.gz"),
    ("gh-proxy.com",     "https://gh-proxy.com/https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.5%2B11/OpenJDK21U-jdk_x64_linux_hotspot_21.0.5_11.tar.gz"),
    ("gh.llkk.cc",       "https://gh.llkk.cc/https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.5%2B11/OpenJDK21U-jdk_x64_linux_hotspot_21.0.5_11.tar.gz"),
    ("GitHub (прямой)",  "https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.5%2B11/OpenJDK21U-jdk_x64_linux_hotspot_21.0.5_11.tar.gz"),
]

PRISM_URL = "https://github.com/PrismLauncher/PrismLauncher/releases/download/11.0.3/PrismLauncher-Linux-Qt6-Portable-11.0.3.tar.gz"

# ─────────────────────────────────────────────────────────────
# Legacy Launcher — .exe-установщик.
# Официальная ссылка есть, но .exe всё равно падает в Wine 11 (WOW64).
# Реально используется Portable .jar.
# ─────────────────────────────────────────────────────────────
LEGACY_MIRRORS = [
    ("legacylauncher.ru (официальный)",
     "https://dl.legacylauncher.ru/legacy/installer"),
    ("GitHub (gradenGnostic)",
     "https://github.com/gradenGnostic/LegacyLauncher/releases/download/v3.5.0/LegacyLauncher.Setup.3.5.0.exe"),
    ("ghfast.top",
     "https://ghfast.top/https://github.com/gradenGnostic/LegacyLauncher/releases/download/v3.5.0/LegacyLauncher.Setup.3.5.0.exe"),
    ("ghproxy.net",
     "https://ghproxy.net/https://github.com/gradenGnostic/LegacyLauncher/releases/download/v3.5.0/LegacyLauncher.Setup.3.5.0.exe"),
    ("gh-proxy.com",
     "https://gh-proxy.com/https://github.com/gradenGnostic/LegacyLauncher/releases/download/v3.5.0/LegacyLauncher.Setup.3.5.0.exe"),
    ("Archive.org",
     "https://archive.org/download/legacy-launcher-for-minecraft/LegacyLauncher_Installer_legacy.exe"),
]

LEGACY_URL = LEGACY_MIRRORS[0][1]

# ─────────────────────────────────────────────────────────────
# Legacy Launcher Portable (.jar) — автоскачивание.
# ─────────────────────────────────────────────────────────────
LEGACY_JAR_MIRRORS = [
    # Официальная прямая ссылка скачивания с сайта Legacy Launcher
    # (отдаёт Portable .jar, поддерживает Range — можно докачивать).
    ("dl.legacylauncher.ru (официальный installer)",
     "https://dl.legacylauncher.ru/legacy/installer"),
    ("go.legacylauncher.ru (официальный)", "https://go.legacylauncher.ru/jar"),
    ("llaun.ch (официальный)",           "https://llaun.ch/jar"),
    ("dl.llaun.ch (прямой)",             "https://dl.llaun.ch/legacy/bootstrap"),
    ("lln4.cc",                          "https://lln4.cc/jar"),
]
LEGACY_JAR_MIN_SIZE = 1 * 1024 * 1024   # реальный .jar ~ 2-5 МБ

# ─────────────────────────────────────────────────────────────
# Wine Mono — НЕ используется (Wine сам предлагает установку).
# ─────────────────────────────────────────────────────────────
WINE_MONO_PATH = Path.home() / ".cache" / "wine" / "wine-mono-9.0.0-x86.msi"
WINE_MONO_MIN_SIZE = 50 * 1024 * 1024

WINE_MONO_MIRRORS = [
    ("GitHub (wine-mono)",
     "https://github.com/wine-mono/wine-mono/releases/download/wine-mono-9.0.0/wine-mono-9.0.0-x86.msi"),
    ("ghfast.top",
     "https://ghfast.top/https://github.com/wine-mono/wine-mono/releases/download/wine-mono-9.0.0/wine-mono-9.0.0-x86.msi"),
    ("WineHQ (прямой)",
     "https://dl.winehq.org/wine/wine-mono/9.0.0/wine-mono-9.0.0-x86.msi"),
]

# Fabulously Optimized — официальный источник: GitHub Releases.
# Скачиваются ТОЛЬКО release-версии (не alpha/beta/rc): фильтруем по
# prerelease=False и additional фильтрами в именах тегов/файлов.
FO_GITHUB_API = "https://api.github.com/repos/Fabulously-Optimized/fabulously-optimized/releases"
FO_MODRINTH_API = "https://api.modrinth.com/v2/project/fabulously-optimized/version"


def fo_mrpack_mirrors(url):
    """Зеркала для .mrpack/ассетов с github.com releases.

    Порядок: 1) пользовательский WI_FO_MRPACK_MIRRORS ("url1,url2", {url}
    подставляется вместо относительной части), 2) gh-прокси из settings.json
    (gh_proxies()), 3) прямой адрес. Прокси решает проблему доступа к
    GitHub из РФ без каких-либо ручных сборок. Не-github URL возвращается
    как есть (один вариант).
    """
    direct = [("GitHub (прямой)", url)]
    if not re.search(r"(?:^|//)(?:www\.)?github\.com/", url):
        return direct
    rel = re.sub(r"^https?://(?:www\.)?github\.com/", "", url)
    out = []
    raw = os.environ.get("WI_FO_MRPACK_MIRRORS", "")
    for m in [x.strip() for x in raw.split(",") if x.strip()]:
        out.append(("custom", m.format(url=url, rel=rel)
                    if "{url}" in m or "{rel}" in m else m + rel))
    out += [(name, prefix + url) for name, prefix in gh_proxies()]
    return out + direct


def find_local_mrpack():
    """Локальный .mrpack сборки: корень репо, затем кэш WINE_DIR.

    НЕ обязателен: обычный путь — скачивание релиза сборки с GitHub через
    gh-прокси. Если файл всё же лежит рядом (офлайн-машина или переопреде-
    ление), сборка ставится полностью офлайн, без GitHub/Modrinth.
    Свежие первыми; битые zip-файлы пропускаются. Возвращает Path или None.
    """
    for base in (REPO_ROOT, WINE_DIR):
        try:
            if not base.is_dir():
                continue
            for p in sorted(base.glob("*.mrpack"),
                            key=lambda p: p.stat().st_mtime, reverse=True):
                # минимальный порог маленький (минимальный валидный zip ~130
                # байт): реальный mrpack — десятки МБ, но тестовые/пустые
                # манифесты тоже должны находиться; мусор отсекает is_zipfile
                if zipfile.is_zipfile(p) and p.stat().st_size > 100:
                    return p
        except Exception:
            continue
    return None


def _ver_tuple(v):
    """'0.3.31+mc1.20.1' / '1.2.0-beta.2' -> (1, 2, 0) — первые числа версии."""
    nums = re.findall(r"\d+", v or "")
    return tuple(int(x) for x in nums[:3]) or (0,)


# Зеркала cdn.modrinth.com (в РФ CDN может блокироваться). API modrinth.com
# при этом остаётся доступен, поэтому проксируем только URL самих файлов.
# Зеркала cdn.modrinth.com. ВНИМАНИЕ (проверено живыми запросами):
# gh-прокси (gh-proxy.com / ghfast.top / ghproxy.net) проксируют ТОЛЬКО
# github.com — на Modrinth CDN они отдают 403/404; mirror.ileo.dev не
# резолвится. Поэтому список пуст: честнее один раз попробовать прямой
# URL, чем гонять пользователя по заведомо мёртвым зеркалам. Если
# появится проверенное рабочее зеркало cdn.modrinth.com — добавь сюда
# префикс (он оборачивает полный URL, как gh-прокси для GitHub).
MRCDN_PROXIES = []


def modrinth_file_mirrors(url):
    """[(label, url)] для файла с cdn.modrinth.com: зеркала + прямой адрес.

    Рабочих публичных зеркал cdn.modrinth.com не существует (см. комментарий
    к MRCDN_PROXIES), поэтому всегда возвращается только прямой URL. Если
    CDN блокируется провайдером — единственный надёжный путь: положить файл
    локально (см. README).
    Для прочих доменов возвращает [] — подмешивать нечего.
    """
    if "cdn.modrinth.com" not in (url or ""):
        return []
    out = [(p.rstrip("/").split("//")[-1], p + url) for p in MRCDN_PROXIES]
    out.append(("Modrinth CDN (прямой)", url))
    return out
# Прямые зеркала .jar с CurseForge CDN (официальный адрес edge.forgecdn.net +
# публичные mirror-домены). Итоговый путь: <база>/files/<id//1000>/<id%1000>/<имя>.jar
CF_EDGE_BASES = [
    "https://edge.forgecdn.net",
    "https://media.curseforge.com",
    "https://addons-ecs.forgesvc.net",
]
OPTIFINE_PAGE = "https://optifine.net/downloads"
FABRIC_META = "https://meta.fabricmc.net/v2/versions/installer"
FABRIC_MAVEN = "https://maven.fabricmc.net/net/fabricmc/fabric-installer"

# Fabric meta API — профили версий (для установки БЕЗ Java, если installer
# недоступен) и maven-репозиторий библиотек.
FABRIC_META_API = "https://meta.fabricmc.net/v2"
MAVEN_FABRIC = "https://maven.fabricmc.net/"
MAVEN_CENTRAL = "https://repo1.maven.org/maven2/"

# Mojang — списки версий и клиентские jar'ы (для доведения версии до конца,
# чтобы лаунчер видел установленный модпак целиком).
MOJANG_VERSION_MANIFEST = "https://launchermeta.mojang.com/mc/game/version_manifest.json"
MOJANG_RESOURCES = "https://resources.download.minecraft.net/"


def _gh_mirror_list(base_url, direct_name="GitHub (прямой)"):
    """base_url + прокси-зеркала из gh_proxies() (+ прямой адрес в конце).

    Префикс прокси ОБЁРТЫВАЕТ полный URL файла (prefix + base_url). Раньше
    возвращались голые префиксы: download_file качал HTML-глажную прокси
    вместо архива, и в сети с блокировкой GitHub DXVK не скачивался вовсе."""
    return [(name, f"{prefix}{base_url}") for name, prefix in gh_proxies()] + [(direct_name, base_url)]


def make_github_mirrors(url):
    """Оборачивает ссылку github.com прокси-зеркалами (для плохих сетей).

    Прокси умеют отдавать ассеты GitHub Releases — поддерживаются все
    форматы ссылок:
      - github.com/<owner>/<repo>/releases/download/<tag>/<file>
        (конкретный релиз);
      - github.com/<owner>/<repo>/releases/latest/download/<file>
        (последний релиз, используется в офлайн-каталоге шейдеров);
      - ghuser.io/<owner>/<repo>@<tag>/<file> — сокращённые ссылки
        (встречаются в конфигах модпаков);
      - адреса с портом (github.com:8080/...) и редирект-пути
        (/releases/latest/..., /releases/tag/...).
    Для api.github.com и прочих URL возвращают пустой список — качаем прямо.
    """
    # Сокращённая форма ghuser/repo@tag/file — свои зеркала.
    canonical = _short_github_form(url)
    if canonical:
        return [(name, f"{prefix}{canonical}") for name, prefix in gh_proxies()]

    if "github.com" not in url:
        return []
    # Только API — прокси не нужны (и ломают запрос), качаем прямо.
    no_scheme = re.sub(r"^\w+://", "", url).lower()
    if no_scheme.startswith("api.github.com") or "://api.github.com" in url.lower():
        return []
    # Архив репозитория (/archive/refs/heads/main.tar.gz) — отдельная цепочка
    # codeload/github/прокси: /releases/ тут нет, старый код возвращал [].
    ma = re.search(r"github\.com(?::\d+)?/([^/]+/[^/]+)/archive/(.+?)\.(tar\.gz|zip)$", url)
    if ma:
        return make_repo_archive_mirrors(ma.group(1), ma.group(2), ma.group(3))
    # Раньше путь вырезался жадным регэкспом «(.+?)/releases», из-за чего
    # адреса с портом (github.com:8080/owner/repo/releases/...) давали битые
    # зеркала (owner/repo:8080). Теперь host и path разделяются явно, а
    # owner/repo берётся non-greedily до '/releases'.
    m = re.search(r"github\.com(?::\d+)?/(.+?)/releases(/.*)?$", url)
    if not m:
        return []
    # Редиректы /releases/latest и /releases/tag/<t> — прямой download-ассет
    # неизвестен; оборачиваем ссылку целиком (прокси следуют редиректам).
    return [(name, f"{prefix}{url}") for name, prefix in gh_proxies()]


def _short_github_form(url):
    """Сокращённая форма ghuser/repo@tag/file (gh.io, github.io, git.io).

    Встречается в конфигах модпаков; раньше не поддерживалась вовсе.
    Возвращает канонический URL releases/download или None.
    """
    m = re.search(r"(?:^|[/:.])g(?:h|it)\.io/(?:github\.(?:io|com)/)?"
                  r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)@([^/?#]+)/([^?#]+)", url)
    if not m:
        m = re.search(r"github\.(?:io|com)/([A-Za-z0-9_.-]+)/"
                      r"([A-Za-z0-9_.-]+)@([^/?#]+)/([^?#]+)", url)
    if not m:
        return None
    owner, repo, tag, asset = m.groups()
    return (f"https://github.com/{owner}/{repo}"
            f"/releases/download/{tag}/{asset}")


def make_dxvk_mirrors(version):
    fname = f"dxvk-{version.lstrip('v')}.tar.gz"
    base = f"https://github.com/doitsujin/dxvk/releases/download/{version}/{fname}"
    return _gh_mirror_list(base)


# ---------- VKD3D-PROTON (D3D12 -> Vulkan) ----------
# DXVK закрывает D3D9/10/11; новые игры на D3D12 требуют VKD3D-Proton.
# Подтверждено api.github.com/repos/HansKristian-Work/vkd3d-proton/releases/
# latest: tag v3.2, ассет vkd3d-proton-3.2.tar.zst (x64/x86 c d3d12.dll и
# d3d12core.dll). Старые релизы шли как .tar.gz — поддерживаем обе формы.
VKD3D_VERSION = "v3.2"
VKD3D_DIR = WINE_DIR / "vkd3d"


def make_vkd3d_mirrors(version):
    """Зеркала релизного ассета VKD3D-Proton (цепочка как у DXVK).

    Новые релизы в .tar.zst, старые в .tar.gz — генерируем обе формы:
    несуществующую download_file отбракует (404/HTML) и пойдёт дальше.
    Универсально для любой версии, без привязки к формату упаковки.
    """
    v = version.lstrip("v")
    base = ("https://github.com/HansKristian-Work/vkd3d-proton/"
            f"releases/download/{version}/")
    out = []
    for fname in (f"vkd3d-proton-{v}.tar.zst", f"vkd3d-proton-{v}.tar.gz"):
        out += _gh_mirror_list(base + fname)
    return out


# ---------- КАТАЛОГ БЕСПЛАТНЫХ ИГР ----------
FREE_GAMES = [
    ("Cave Story",            "https://www.cavestory.org/downloads/cavestoryen.zip"),
    ("Doom (shareware)",      "https://distro.ibiblio.org/slitaz/sources/packages/d/doom1.wad"),
    ("OpenTTD (Windows)",     "https://cdn.openttd.org/openttd-releases/latest/openttd-windows.zip"),
    ("Wolfenstein 3D",        "https://distro.ibiblio.org/slitaz/sources/packages/w/wolf3d.zip"),
    ("SuperTux (Linux AppImage)", "https://github.com/SuperTux/supertux/releases/download/v0.6.3/SuperTux-v0.6.3-x86_64.AppImage"),
    ("Battle for Wesnoth",    "https://sourceforge.net/projects/wesnoth/files/latest/download"),
]

# ---------- ТОРРЕНТ-КЛИЕНТ ----------
# Нативный qBittorrent (без Wine): сначала PATH, затем portable-сборка здесь.
TORRENT_DIR = WINE_DIR / "torrent"
# Официальный Linux AppImage qBittorrent (портативная сборка, GitHub проекта).
QBITTORRENT_VERSION = "5.3.1"
QBITTORRENT_APPIMAGE = f"qbittorrent-{QBITTORRENT_VERSION}_x86_64.AppImage"
QBITTORRENT_URL = (
    "https://github.com/qbittorrent/qBittorrent/releases/download/"
    f"release-{QBITTORRENT_VERSION}/{QBITTORRENT_APPIMAGE}")
QBITTORRENT_MIN_SIZE_MB = 60

# uTorrent 2.2.1 build 25302 — последняя версия без рекламы/майнера.
# Качается ТОЛЬКО из GitHub Releases ЭТОГО репозитория (владелец один раз
# кладёт оригинальный exe в релиз с тегом ниже); сторонние файлопомойки не
# используются. Подлинность — по закреплённому SHA-256 оригинального файла.
# ---------- САМ ЛАУНЧЕР (selfupdate / netcheck) ----------
SELFUPDATE_OWNER = "Godlike-Bagheera"
SELFUPDATE_REPO = "wine-installer"
SELFUPDATE_BRANCH = "main"

# LunarG SDK — ТОЛЬКО последний фолбэк загрузчика Vulkan (WI_VULKAN_SDK=1):
# бинарники SDK могут требовать glibc новее системной (РЕД ОС 8 = 2.28).
VULKAN_SDK_VERSION = "1.3.296.0"
VULKAN_SDK_URL = (
    "https://sdk.lunarg.com/sdk/download/"
    f"{VULKAN_SDK_VERSION}/linux/vulkansdk-linux-x86_64-{VULKAN_SDK_VERSION}.tar.xz")

UTORRENT_OWNER = "Godlike-Bagheera"
UTORRENT_REPO = "wine-installer"
UTORRENT_TAG = "utorrent-2.2.1-25302"
UTORRENT_ASSET = "utorrent-2.2.1-25302.exe"
UTORRENT_SIZE = 399736
# SHA-256 оригинального utorrent.exe 2.2.1 build 25302 (399 736 байт, 2011).
# Цепочка сверки: NSRL (NIST) даёт MD5/SHA-1/размер для uTorrent 2.2.1.25302,
# VirusTotal связывает их с этим SHA-256; MD5 bb2fcfa2415d0f08653157d8e998d342
# независимо опубликован OldVersion.com и FileSoul. Несовпадение = подмена.
UTORRENT_SHA256 = "4474c6f3fdde3f3aca6358cf939818fe8876d0a5ac9a4d213df2862827c41212"

# SHA-256 критичных ПИНОВАННЫХ ассетов (проверено реальной закачкой + GitHub API).
# Wine continuous-stable пересобирается — его digest берётся динамически из API.
FILE_SHA256 = {
    "dxvk-2.4.1.tar.gz": "7b23db4e1386b5d9a3ec0d83daa8b06096b758639185c11a673373a5ae478d54",
    "dxvk-2.3.1.tar.gz": "c51416d873ced17a6a52d1fb288f887148e9ab7841f25233b6aae24853956d2c",
    "dxvk-2.4.tar.gz": "784eb023fb8da8868aa562c30ef5562989211fc9fda6bc5155d95e28049fccc7",
    "dxvk-2.3.tar.gz": "8059c06fc84a864122cc572426f780f35921eb4e3678dc337e9fd79ee5a427c0",
    "dxvk-1.10.3.tar.gz": "8d1a3c912761b450c879f98478ae64f6f6639e40ce6848170a0f6b8596fd53c6",
    "vkd3d-proton-3.2.tar.zst": "48c7bec7ce0846d045d97998a66a9d1a34bc7643ef6dae75a3cb81e810d08d9b",
    "aria2-1.35.0-static-linux-amd64.tar.gz": "b7903bc1de45d1d006cf7ce900aa21b8f3e716c0ff8b548c1252978a478a4d72",
}


def sha256_for(url):
    """Ожидаемый SHA-256 по имени ассета (пинованные версии). None — нет в таблице."""
    name = str(url).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].split("?")[0]
    return FILE_SHA256.get(name)

