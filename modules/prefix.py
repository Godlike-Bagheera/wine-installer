"""Wine-префикс, пути, окружение, per-game «бутылки»."""
import hashlib
import os
import re
import time
import subprocess
import shutil
from pathlib import Path
from modules import debug, state
from modules.colors import ok, info, err, BOLD, RESET
from modules.config import (
    WINE_PREFIX, WINE_BIN, DXVK_DIR, DXVK_LEGACY_DIR, DXVK_OVERRIDES,
    PREFIXES_DIR, HOME, DEFAULT_PREFIX, VKD3D_DIR, VKD3D_OVERRIDES,
)

def get_prefix_path(exe_path=None):
    # exe уже лежит внутри бутылки (репак поставил игру в префикс
    # установщика): запускаем в НЕЙ. Иначе игра получила бы пустой новый
    # префикс без файлов игры и редистов — «установилась, но не запускается».
    if exe_path is not None:
        try:
            rp = Path(exe_path).resolve()
            for bottle in (WINE_PREFIX, *PREFIXES_DIR.glob("*")):
                dc = bottle / "drive_c"
                if dc.is_dir() and dc.resolve() in rp.parents:
                    return bottle
        except (OSError, RuntimeError):
            pass
    # Флаг читаем из state (ставится settings.apply_settings из settings.json),
    # а не из константы config — иначе настройка не применялась бы без рестарта.
    if state.USE_PER_GAME_PREFIX and exe_path is not None:
        p = Path(exe_path)
        safe_name = re.sub(r"[^\w\-]", "_", p.stem)[:40]
        # Разные игры часто имеют одинаковое имя исполняемого файла
        # (game.exe, launcher.exe, start.exe...) — раньше их бутылки
        # молча сливались в один префикс PREFIXES_DIR/<stem>. Добавляем
        # короткий хеш полного пути exe: коллизия исчезает, путь остаётся
        # детерминированным (одна игра = одна бутылка).
        digest = hashlib.sha1(str(p.resolve()).encode("utf-8")).hexdigest()[:8]
        return PREFIXES_DIR / f"{safe_name}-{digest}"
    return WINE_PREFIX


def get_wine_env(use_dxvk=True, exe_path=None):
    prefix = get_prefix_path(exe_path)
    env = os.environ.copy()
    env["WINEPREFIX"] = str(prefix)
    if use_dxvk and (DXVK_DIR.exists() or DXVK_LEGACY_DIR.exists()) and vulkan_ok():
        ov = DXVK_OVERRIDES
        if VKD3D_DIR.exists():
            ov = ov + ";" + VKD3D_OVERRIDES
        env["WINEDLLOVERRIDES"] = ov
    if state.USE_DXVK_HUD:
        env["DXVK_HUD"] = "fps"
    if state.USE_MANGOHUD:
        env["MANGOHUD"] = "1"
        try:
            from modules import mangohud
            mangohud.ensure_config()
            for k, v in mangohud.overlay_env(mangohud.detect_mangohud()).items():
                if k in ("LD_PRELOAD", "LD_LIBRARY_PATH") and env.get(k):
                    env[k] = v + ":" + env[k]
                else:
                    env[k] = v
        except Exception as e:
            debug.dbg_exc(e, "prefix/mangohud-conf")
    return env


def vulkan_ok():
    """Есть ли рабочий Vulkan (vulkaninfo --summary). Кэш на сессию.

    Нет утилиты vulkaninfo — НЕ блокируем DXVK (оптимистично): отсутствие
    утилиты не доказывает отсутствие Vulkan. Явный отказ/нет устройств ->
    False (DXVK-overrides не навязываются; игру чинит автофикс dxvk_off).
    """
    cached = getattr(vulkan_ok, "_cache", None)
    if cached is not None:
        return cached
    result = True
    summary = None
    exe = shutil.which("vulkaninfo")
    if exe:
        try:
            r = subprocess.run([exe, "--summary"], capture_output=True,
                               text=True, timeout=10)
            out = (r.stdout or "") + (r.stderr or "")
            summary = out
            result = (r.returncode == 0 and "deviceName" in out)
        except Exception as e:
            debug.dbg_exc(e, "vulkan_ok")
            result = True
    vulkan_ok._cache = result
    vulkan_ok._summary = summary
    return result


def _nvidia_version_sources():
    """Тексты /proc/driver/nvidia/version и /sys/module/nvidia/version."""
    for p in ("/proc/driver/nvidia/version", "/sys/module/nvidia/version"):
        try:
            yield Path(p).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue


def nvidia_driver_version():
    """Версия проприетарного драйвера NVIDIA (строка) или None.

    Источник — реальный драйвер ядра: /proc/driver/nvidia/version (NVRM),
    затем /sys/module/nvidia/version. nouveau этих файлов не имеет."""
    for text in _nvidia_version_sources():
        m = re.search(r"Kernel Module\s+(\d+(?:\.\d+)+)", text)
        if m:
            return m.group(1)
        t = text.strip()
        if re.fullmatch(r"\d+(?:\.\d+)+", t):
            return t
    return None


def vulkan_api_from_driver(driver_ver):
    """Оценка Vulkan API по версии драйвера NVIDIA (когда vulkaninfo нет).

    470.xx → 1.2 (DXVK legacy 1.10.3); 510+ → 1.3 (DXVK 2.x). Совсем старые
    ветки оцениваем консервативно. None — не NVIDIA / не распарсилось."""
    if not driver_ver:
        return None
    m = re.match(r"(\d+)", str(driver_ver))
    if not m:
        return None
    major = int(m.group(1))
    if major >= 510:
        return (1, 3)
    if major >= 450:
        return (1, 2)
    if major >= 390:
        return (1, 1)
    return None


def vulkan_confirmed():
    """Vulkan реально подтверждён (vulkaninfo показал устройства)?"""
    out = getattr(vulkan_ok, "_summary", None) or ""
    return bool(vulkan_ok() and "deviceName" in out)


def vulkan_api_version():
    """Максимальная версия Vulkan API: (major, minor) или None.

    Сначала vulkaninfo --summary; если утилиты нет (школьный ПК без
    vulkan-tools) — оцениваем по версии драйвера NVIDIA, чтобы не ставить
    DXVK 2.x вслепую на Vulkan 1.2. Кэш общий с vulkan_ok()."""
    from modules import download
    if download._HOT_PATH:
        # Горячий путь запуска игры: только уже прогретый кэш, без новых
        # subprocess-проб (vulkaninfo/драйвер). Пробу делает bootstrap/preflight.
        out = getattr(vulkan_ok, "_summary", None)
        if out:
            vers = re.findall(r"apiVersion\s*=\s*(\d+)\.(\d+)", out)
            if vers:
                return max((int(a), int(b)) for a, b in vers)
        return getattr(vulkan_api_version, "_probe_api", None)
    vulkan_ok()  # прогревает кэш и _summary
    out = getattr(vulkan_ok, "_summary", None)
    if out:
        vers = re.findall(r"apiVersion\s*=\s*(\d+)\.(\d+)", out)
        if vers:
            return max((int(a), int(b)) for a, b in vers)
    drv = vulkan_api_from_driver(nvidia_driver_version())
    if drv:
        return drv
    if getattr(vulkan_api_version, "_probe_done", False):
        return getattr(vulkan_api_version, "_probe_api", None)
    api = None
    try:
        from modules import vulkan_probe
        api = vulkan_probe.probe_best_api(vulkan_probe.vulkan_probe())
    except Exception as e:
        debug.dbg_exc(e, "vulkan_api_version/probe")
    vulkan_api_version._probe_done = True
    vulkan_api_version._probe_api = api
    return api


def dxvk_legacy_override():
    """Ручной выбор ветки DXVK: env WI_DXVK_LEGACY или настройка dxvk_legacy.

    True — legacy 1.10.3, False — modern 2.x, None — авто (по Vulkan)."""
    env = os.environ.get("WI_DXVK_LEGACY", "").strip().lower()
    if env in ("1", "true", "yes", "on", "да", "legacy"):
        return True
    if env in ("0", "false", "no", "off", "нет", "modern"):
        return False
    try:
        from modules.settings import load_settings
        val = load_settings().get("dxvk_legacy", "auto")
    except Exception:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        v = val.strip().lower()
        if v in ("1", "true", "yes", "on", "да", "legacy"):
            return True
        if v in ("0", "false", "no", "off", "нет", "modern"):
            return False
    return None


def cached_vulkan_api():
    """Vulkan API из уже прогретого кэша, БЕЗ нового subprocess-опроса.

    Горячий путь запуска игры не должен дёргать vulkaninfo прямо перед
    Popen игры: пробу делает preflight/bootstrap заранее (детерминизм
    запуска и тестов gamescope-ретрая). None — ещё не опрашивали."""
    return vulkan_api_version()


_UNSET = object()


def dxvk_legacy_needed(api=_UNSET):
    """Нужна ли legacy-ветка DXVK 1.10.3 (Vulkan 1.1/1.2).

    Ручной override (env/настройка) важнее автоопределения. Vulkan 1.0 —
    НЕ legacy: на 1.0 не работает ни одна ветка DXVK (wined3d/OpenGL).
    api=... — использовать готовое значение (без нового опроса)."""
    ov = dxvk_legacy_override()
    if ov is not None:
        return ov
    v = vulkan_api_version() if api is _UNSET else api
    return v is not None and (1, 1) <= v < (1, 3)


def kill_wineserver(exe_path=None):
    """Убивает wineserver префикса игры (иначе бутылка «занята» при автофиксе).

    Тихо, если Wine не скачан. exe_path задаёт per-game префикс.
    """
    try:
        if not WINE_BIN.exists():
            return False
        env = get_wine_env(use_dxvk=False, exe_path=exe_path)
        subprocess.run([str(WINE_BIN), "wineserver", "-k"], env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=15, check=False)
        return True
    except Exception as e:
        debug.dbg(f"kill_wineserver: {e}")
        return False


# ── Ожидание чужого wineboot: не стартуем поверх незавершённого создания ──
_BOOT_WAIT_S = 300      # сколько ждём чужой boot
_BOOT_POLL_S = 2        # интервал опроса готовности
_BOOT_STALE_S = 600     # lock старше этого — считаем протухшим


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _boot_lock_path(prefix):
    return prefix / ".wineboot_lock"


def _read_boot_lock(prefix):
    try:
        raw = _boot_lock_path(prefix).read_text(encoding="utf-8").strip()
        pid_s, ts_s = raw.split(",", 1)
        return int(pid_s), float(ts_s)
    except (OSError, ValueError):
        return None


def _wait_other_boot(prefix, system32, marker):
    """Ждём, пока другой процесс доделает префикс. True — готов."""
    info("Префикс уже создаётся другим процессом — жду завершения…")
    deadline = time.time() + _BOOT_WAIT_S
    while time.time() < deadline:
        if marker.exists() and system32.exists():
            ok("Префикс готов (дождались другого процесса)")
            return True
        time.sleep(_BOOT_POLL_S)
    return False


def ensure_prefix(force_boot=False, exe_path=None):
    prefix = get_prefix_path(exe_path)
    system32 = prefix / "drive_c" / "windows" / "system32"
    marker = prefix / ".wineboot_done"

    if marker.exists() and system32.exists() and not force_boot:
        return True

    # Атомарный захват boot-lock: O_CREAT|O_EXCL создаёт файл, только если его
    # ещё нет — проверка и запись одной операцией. Раньше они были раздельны,
    # и два одновременных старта оба запускали wineboot поверх друг друга.
    try:
        prefix.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        debug.dbg_exc(e, "ensure_prefix/mkdir")
    for _ in range(5):
        try:
            fd = os.open(str(_boot_lock_path(prefix)),
                         os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            lock = _read_boot_lock(prefix)
            if lock:
                pid, ts = lock
                if (pid != os.getpid() and _pid_alive(pid)
                        and (time.time() - ts) < _BOOT_STALE_S):
                    if _wait_other_boot(prefix, system32, marker):
                        return True
                    err("Другой процесс не завершил создание префикса — запуск отложен")
                    return False
            # lock протух/битый/остался от нас же — снимаем и захватываем заново
            try:
                _boot_lock_path(prefix).unlink(missing_ok=True)
            except OSError:
                break  # не снять (права?) — работаем без lock, best-effort
            continue
        except OSError as e:
            debug.dbg_exc(e, "ensure_prefix/lock")
            break
        else:
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(f"{os.getpid()},{time.time()}")
            except OSError as e:
                debug.dbg_exc(e, "ensure_prefix/lock-write")
            break

    if not system32.exists():
        if state.USE_PER_GAME_PREFIX and exe_path is not None:
            info(f"{BOLD}Создаю отдельную «бутылку» для {Path(exe_path).stem} (1–3 минуты)...{RESET}")
        else:
            info(f"{BOLD}Создаю Wine-префикс (1–3 минуты)...{RESET}")
    else:
        info(f"{BOLD}Обновляю Wine-префикс...{RESET}")

    try:
        subprocess.run(
            [str(WINE_BIN), "wineboot", "-u"],
            env=get_wine_env(use_dxvk=False, exe_path=exe_path),
            timeout=300, check=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception as e:
        debug.dbg_exc(e, "ensure_prefix/wineboot")
        err(f"wineboot не сработал: {e}")
        return False
    finally:
        try:
            _boot_lock_path(prefix).unlink(missing_ok=True)
        except OSError:
            pass

    if system32.exists():
        try:
            marker.write_text(str(time.time()), encoding="utf-8")
        except Exception as e:
            debug.dbg_exc(e, "prefix")
        ok("Префикс готов")
        return True

    err("Префикс не создан")
    return False

def get_minecraft_game_path():
    return str(
        WINE_PREFIX / "drive_c" / "users" / "stud" / "AppData" /
        "Roaming" / ".tlauncher" / "legacy" / "Minecraft" / "game"
    )


# ═══════════════════════════════════════════════════════════════════
#  ПОИСК .minecraft (реальные директории игры на системе)
# ═══════════════════════════════════════════════════════════════════

_MC_MARKERS = ("versions", "assets", "libraries")
# Папки с бэкапами миров (см. modules/worlds.py): их содержимое — копии
# реальных директорий игры, сами по себе игровыми каталогами не являются.
_MC_BACKUP_MARKER = "minecraft-worlds"


def _in_worlds_backup(p):
    """True, если путь лежит внутри папки-бэкапа миров «minecraft-worlds».

    Иначе find_minecraft_dirs() принимает скопированные вместе с мирами
    версии/ за настоящую директуру игры (проблема: saveworlds начинает
    копировать бэкап сам в себя, а loadworlds грузит миры в бэкап)."""
    try:
        parts = [x.lower() for x in Path(p).resolve().parts]
    except OSError:
        parts = [x.lower() for x in Path(p).parts]
    return _MC_BACKUP_MARKER in parts


def _looks_like_mc_dir(p):
    """Папка похожа на директорию Minecraft: называется .minecraft/ game/
    и содержит хотя бы один маркер (versions/assets/libraries), либо в ней
    есть versions/ c json-профилями. Пути внутри бэкапа миров отбрасываются."""
    try:
        if not p.is_dir():
            return False
        if _in_worlds_backup(p):
            return False
        names = {p.name.lower(), (p.parent.name + "/" + p.name).lower()}
        marker_ok = any((p / m).is_dir() for m in _MC_MARKERS)
        named_ok = (
            p.name.lower() == ".minecraft"
            or "minecraft" in p.name.lower()
            or "minecraft/game" in " ".join(names)
            or p.name.lower() == "game" and p.parent.name.lower() in (".tlauncher", "legacy", "minecraft")
        )
        if not (marker_ok or named_ok):
            return False
        # если названа как mc, но маркеров нет — всё равно годится (свежий install)
        return True
    except Exception:
        return False


def find_minecraft_dirs(limit=12):
    """Ищет папки .minecraft (и аналоги Legacy/Prism) по типичным местам:
    HOME, Roaming-префиксы Wine. Возвращает список Path, отсортированный:
    сначала папки с непустым versions/, затем остальные."""
    candidates = []

    def add(p):
        try:
            p = Path(p)
            rp = str(p.resolve())
            if _looks_like_mc_dir(p) and rp not in seen:
                seen.add(rp)
                candidates.append(p)
        except Exception as e:
            debug.dbg_exc(e, "prefix")
    seen = set()

    # 1) Прямые типовые пути
    direct = [
        HOME / ".minecraft",
        HOME / ".tlauncher" / "legacy" / "Minecraft" / "game",
        WINE_PREFIX / "drive_c" / "users" / "stud" / ".minecraft",
        WINE_PREFIX / "drive_c" / "users" / "stud" / "AppData" / "Roaming" / ".minecraft",
        WINE_PREFIX / "drive_c" / "users" / "stud" / "AppData" / "Roaming" / ".tlauncher" / "legacy" / "Minecraft" / "game",
    ]
    # "/root/.minecraft" — эвристика для запуска от root. При WI_FAKE_HOME=1
    # (тесты с изолированным HOME) её использовать нельзя: иначе тесты под
    # root начинают трогать реальный ~/.minecraft настоящего пользователя.
    if os.environ.get("WI_FAKE_HOME") != "1":
        direct.append(Path("/root/.minecraft"))
    for d in direct:
        add(d)

    # 2) Все префиксы wine-portable/prefixes/*/drive_c/users/<user>/...
    try:
        for pref in [DEFAULT_PREFIX, *PREFIXES_DIR.glob("*")]:
            users_dir = pref / "drive_c" / "users"
            if not users_dir.is_dir():
                continue
            for user in users_dir.iterdir():
                add(user / ".minecraft")
                add(user / "AppData" / "Roaming" / ".minecraft")
                add(user / "AppData" / "Roaming" / ".tlauncher" / "legacy" / "Minecraft" / "game")
    except Exception as e:
        debug.dbg_exc(e, "prefix")
    # 3) Ограниченный обход HOME глубиной 3 на предмет папок .minecraft
    try:
        skip = {"wine-portable", ".cache", ".local", ".config", ".git",
                "node_modules", "__pycache__", ".mozilla", ".thunderbird",
                ".steam", ".var", ".npm", ".cargo", ".rustup", "snap", "flatpak"}
        for a in HOME.iterdir():
            try:
                if not a.is_dir() or a.name in skip or a.name.startswith("."):
                    continue
                add(a / ".minecraft")
                for b in a.iterdir():
                    try:
                        if b.is_dir() and b.name.lower() == ".minecraft":
                            add(b)
                    except Exception:
                        continue
            except Exception:
                continue
    except Exception as e:
        debug.dbg_exc(e, "prefix")
    def score(p):
        try:
            vdir = p / "versions"
            n = len([d for d in vdir.iterdir() if d.is_dir()]) if vdir.is_dir() else -1
        except Exception:
            n = -1
        return (-n, str(p))

    candidates.sort(key=score)
    return candidates[:limit]


def choose_minecraft_dir(auto=True):
    """Возвращает выбранную директорию игры (Path) или None.

    Если найдена одна — берётся она; если несколько и auto=False —
    спрашиваем пользователя. Раньше условие было инвертировано
    (`if len(found) == 1 or auto: return found[0]`) и ветка опроса была
    недостижимой: при нескольких папках всегда молча бралась первая
    попавшаяся игра, а интерактивный выбор не предлагался никогда.
    """
    found = find_minecraft_dirs()
    if not found:
        return None
    if len(found) == 1:
        return found[0]
    if auto:
        info(f"Найдено несколько директорий игры, беру первую: {found[0]}")
        return found[0]
    print(f"{BOLD}Найдено несколько папок Minecraft:{RESET}")
    for i, p in enumerate(found, 1):
        print(f"  {i}) {p}")
    try:
        choice = input("Выбор [1]: ").strip() or "1"
        idx = int(choice) - 1
        # «0»/«-1» раньше молча брали элемент с конца списка
        if 0 <= idx < len(found):
            return found[idx]
        return found[0]
    except (ValueError, KeyboardInterrupt, EOFError):
        return found[0]


def show_minecraft_paths():
    from modules.colors import CYAN
    game_linux = get_minecraft_game_path()
    game_win = r"C:\users\stud\AppData\Roaming\.tlauncher\legacy\Minecraft\game"
    print(f"\n{BOLD}Пути Minecraft:{RESET}")
    print("  Linux (для OptiFine через java):")
    print(f"    {CYAN}{game_linux}{RESET}")
    print("  Windows (для .exe):")
    print(f"    {CYAN}{game_win}{RESET}")
    found = find_minecraft_dirs()
    if found:
        print("  Найденные реальные папки игры:")
        for p in found:
            print(f"    {CYAN}{p}{RESET}")
    else:
        print("  Папки .minecraft на системе не найдены.")
    print()
