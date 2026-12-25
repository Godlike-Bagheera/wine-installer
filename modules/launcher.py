"""Поиск .exe и запуск через Wine (+ gamescope, MangoHud, TTS).

Игры запускаются в ФОНОВОМ режиме: subprocess.Popen + фоновый поток-читатель
лога. Терминал сразу остаётся доступным для команд (gamestatus / stopgame /
waitgame / games). proc.wait() больше не блокирует меню.
"""
import os
import re
import sys
import time
import shutil
import threading
import subprocess
from pathlib import Path
from modules import debug, state
from modules.colors import ok, info, warn, err, hint, CYAN, BOLD, RESET
from modules.config import (
    HOME, WINE_BIN, LOG_DIR, PRIORITY_DIRS, EXCLUDE_DIRS,
    SUPPORTED_EXT, OK_RUN_SECONDS,
)
from modules.prefix import ensure_prefix, get_wine_env
from modules.smooth import smooth_env, pre_launch, post_launch, start_compositor_blocker
from modules.wine import install_dxvk_to_wine
from modules.winetricks import (
    detect_missing_libs, filter_line,
)
from modules.settings import load_settings, load_history, update_history
from modules.gamemode import gamemode_available
from modules import gamestate


_taken_names = set()


def _unique_name(stem):
    """Уникальное имя процесса в реестре: game, game#2, game#3 ...

    Учитывает и живые процессы, и зарезервированные имена (_taken_names):
    раньше тут стоял getattr(_taken_names, "s", set()) — у обычного set нет
    атрибута "s", резерв всегда был пуст и два запуска одного exe подряд
    могли столкнуться в реестре (второй затирал первого)."""
    taken = set(gamestate.running()) | _taken_names
    if stem not in taken:
        return stem
    i = 2
    while f"{stem}#{i}" in taken:
        i += 1
    return f"{stem}#{i}"


def stop_all_games():
    """Exit-guard: корректно останавливает все активные фоновые игры."""
    try:
        from modules import torrent_fix
        torrent_fix.graceful_stop_tracked()
    except Exception as e:
        debug.dbg_exc(e, "stop_all_games/torrent")
    n = gamestate.stop_all(kill_after=5)
    if n:
        info(f"Остановлено активных игр: {n}")
    return n


def cmd_game_status():
    """Команда gamestatus — что запущено прямо сейчас."""
    games = gamestate.running()
    if not games:
        info("Активных игр нет.")
        hint("Запусти игру (<имя.exe>) — терминал останется доступен.")
        return True
    print(f"\n{BOLD}═══ АКТИВНЫЕ ИГРЫ ═══{RESET}")
    for name, g in sorted(games.items()):
        print(f"  {CYAN}{name}{RESET}: pid {g['proc'].pid}, "
              f"идёт {gamestate.fmt_elapsed(g['start'])}")
        print(f"    {Path(g['path']).name}  {CYAN}{g['path']}{RESET}")
        if g.get("log"):
            print(f"    лог: {g['log']}")
    hint("stopgame <имя|all> — остановить, waitgame <имя> — дождаться выхода.")
    return True


def cmd_stopgame(arg=""):
    """Команда stopgame — остановка фоновых игр (по имени или all)."""
    games = gamestate.running()
    if not games:
        info("Активных игр нет.")
        return True
    arg = (arg or "").strip().lower()
    if arg in ("", "all", "все"):
        stopped_one = False
        for name in list(games):
            if gamestate.stop_one(name):
                ok(f"Остановлено: {name}")
                stopped_one = True
        if not stopped_one:
            info("Все процессы уже завершились сами.")
        return True
    # точное имя или префикс (game -> game#2 тоже подходит)
    matches = [n for n in games if n.lower() == arg] or \
              [n for n in games if n.lower().startswith(arg)]
    if not matches:
        err(f"Игра '{arg}' не найдена среди запущенных.")
        hint(f"Запущено: {', '.join(sorted(games))}")
        return True
    name = matches[0]
    if gamestate.stop_one(name):
        ok(f"Остановлено: {name}")
    else:
        info(f"'{name}' уже завершилась — убрано из списка.")
    return True


def cmd_waitgame(arg=""):
    """Команда waitgame — дождаться завершения фоновой игры."""
    games = gamestate.running()
    if not games:
        info("Нет активных игр — ждать нечего.")
        return True
    arg = (arg or "").strip().lower()
    if arg:
        matches = [n for n in games if n.lower() == arg] or \
                  [n for n in games if n.lower().startswith(arg)]
        if not matches:
            err(f"Игра '{arg}' не запущена.")
            return True
        name = matches[0]
    elif len(games) == 1:
        name = next(iter(games))
    else:
        names = ", ".join(sorted(games))
        try:
            name = input(f"{CYAN}Какую ждать? ({names}): {RESET}").strip()
        except (KeyboardInterrupt, EOFError):
            return True
        if name not in games:
            err(f"Нет такой игры: {name}")
            return True
    g = games[name]
    info(f"Жду завершения '{name}' (Ctrl+C — перестать ждать)...")
    try:
        rc = g["proc"].wait()
    except KeyboardInterrupt:
        warn("Перестал ждать. Игра продолжает работать в фоне.")
        return True
    secs = gamestate.fmt_elapsed(g["start"])
    gamestate.unregister(name)
    if rc == 0:
        ok(f"'{name}' завершилась сама (время в игре: {secs}).")
    else:
        warn(f"'{name}' завершилась с кодом {rc} (время: {secs}).")
        if g.get("log"):
            hint(f"Лог: {g['log']}")
    return True


def _safe_int(s):
    """int() без падения: isdigit() истинно для «²»/«٣», а int("²") — ValueError."""
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def cmd_games_list(arg=""):
    """Команда games — найденные игры (games <номер> — запуск) + история.

    games скан — принудительный перескан корней («Диск D», тома, столы).
    Без аргумента показывает нумерованный список найденного и историю.
    """
    arg = (arg or "").strip().lower()
    refresh = arg in ("скан", "scan", "обновить", "rescan")
    found = scan_games(refresh=refresh)
    n = _safe_int(arg) if arg.isdigit() else None
    if n is not None:
        if 1 <= n <= len(found):
            launch(found[n - 1])
        else:
            err(f"Нет игры #{n} (games скан — обновить список)")
        return True
    print(f"\n{BOLD}═══ ИГРЫ ═══{RESET}")
    if found:
        print("  Найдены на дисках (games <номер> — запустить):")
        for i, p in enumerate(found, 1):
            print(f"  {i}) {p.name}  [{p.parent}]")
    else:
        info("Игры не найдены (games скан — поискать заново).")
    data = load_history()
    games_hist = data.get("games", [])
    active = gamestate.running()
    if games_hist:
        print("\n  История (номер или !! — запустить снова):")
    else:
        info("История пуста.")
    for i, g in enumerate(games_hist, 1):
        p = Path(g["path"])
        mark = ""
        for name in active:
            if name.split("#")[0].lower() == p.stem.lower():
                mark = f"  {CYAN}[активна]{RESET}"
                break
        print(f"  {i}) {p.name}  (запусков: {g.get('count', 1)}){mark}")
    if active:
        print("\n  Активные прямо сейчас:")
        for line in gamestate.status_lines():
            print(line)
    hint("games <номер> — запуск найденной; games скан — перескан; stopgame — остановить.")
    return True


def get_log_path(exe_path):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    name = re.sub(r"[^\w\-]", "_", exe_path.stem)[:40]
    p = LOG_DIR / f"{name}_{stamp}.log"
    # Два запуска одного exe в одну секунду (batch/быстрый рестарт) не должны
    # затирать лог друг друга — добавляем суффикс _2, _3, ...
    i = 2
    while p.exists():
        p = LOG_DIR / f"{name}_{stamp}_{i}.log"
        i += 1
    return p


# Known-шум, который прячем из ПОКАЗЫВАЕМОГО хвоста (полный лог на диске цел).
_LOG_NOISE = (
    "max system bytes", "system bytes", "in use bytes",
    "failed to create dri2 screen", "libgamemodeauto", "elf_search_auxv",
    "LD_PRELOAD",
)
_MEANINGFUL_RE = re.compile(
    r"\berr:|\bwine:|Unhandled|page fault|not found|failed to load", re.I)
_winedbg_retried = set()


def _is_log_noise(line):
    return any(p in line for p in _LOG_NOISE)


def meaningful_log_lines(content):
    """Осмысленные строки падения (err:/wine:/Unhandled/page fault/...) без шума."""
    return [l for l in content.splitlines()
            if not _is_log_noise(l) and _MEANINGFUL_RE.search(l)]


def show_log(log_path, lines=40):
    from modules.colors import DIM
    if not log_path.exists() or log_path.stat().st_size == 0:
        warn("Лог пустой.")
        return
    try:
        content = log_path.read_text(encoding="utf-8", errors="replace")
        visible = [l for l in content.splitlines() if not _is_log_noise(l)]
        tail = visible[-lines:]
        print(f"{DIM}{'─' * 60}{RESET}")
        print(f"{BOLD}Последние {len(tail)} строк лога:{RESET}")
        print(f"{DIM}{'─' * 60}{RESET}")
        for line in tail:
            print(line)
        print(f"{DIM}{'─' * 60}{RESET}")
        if not meaningful_log_lines(content):
            warn("Осмысленных строк нет — лог заглушен WINEDEBUG=-all.")
        hint(f"Полный лог: {log_path}")
    except Exception as e:
        debug.dbg_exc(e, "show_log")
        err(f"Не прочитать лог: {e}")


def scan_dir(base, targets, max_depth):
    found = []
    base_depth = len(base.parts)
    try:
        for root, dirs, files in os.walk(base):
            current_depth = len(Path(root).parts) - base_depth
            if current_depth >= max_depth:
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS and not d.startswith(".")]
            for fn in files:
                if fn.lower() in targets:
                    found.append(Path(root) / fn)
    except (PermissionError, OSError):
        pass
    return found


def _find_native_launcher(name):
    """Нативные (Linux, НЕ wine/.exe) лаунчеры: Prism Launcher и т.п.

    Ищем точное имя файла среди исполняемых файлов в PRISM_DIR — только
    файлы, не папки (папка `PrismLauncher/` или `PrismLauncherIcons/`
    «запускается» невозможным образом). Если кандидатов несколько —
    берём самый крупный (настоящий ELF-бинарник больше заглушек).
    Возвращает Path или None.
    """
    from modules.config import PRISM_DIR
    try:
        target = name.lower().strip()
    except Exception:
        return None
    if not target or not PRISM_DIR.exists():
        return None
    candidates = []
    for root, dirs, files in os.walk(PRISM_DIR):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS and not d.startswith(".")]
        for f in files:
            if f.lower() != target:
                continue
            p = Path(root) / f
            try:
                if not p.is_file() or not os.access(p, os.X_OK):
                    continue
                size = p.stat().st_size
            except OSError:
                continue
            candidates.append((size, p))
    if not candidates:
        return None
    candidates.sort(key=lambda t: t[0], reverse=True)
    return candidates[0][1]


def launch_native(path):
    """Запуск нативного Linux-приложения (без Wine) через общий механизм."""
    if "qbittorrent" in path.name.lower():
        try:
            from modules import torrent_fix
            torrent_fix.graceful_stop_tracked()
            torrent_fix.selfheal("start")
        except Exception as e:
            debug.dbg_exc(e, "launch_native/torrent-selfheal")
    info(f"Движок: {BOLD}нативный Linux{RESET} (без Wine)")
    return launch(path, engine="native")


def _clean_path_input(name):
    """Нормализация пути из ввода: кавычки, file://, пробелы по краям."""
    s = (name or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        s = s[1:-1].strip()
    if s.lower().startswith("file://"):
        from urllib.parse import unquote, urlparse
        s = unquote(urlparse(s).path)
    return s


# Установщики/редисты/краш-хендлеры — не главные exe игры
_JUNK_EXE_RE = re.compile(
    r"^(?:unins|setup|install|vcredist|dxsetup|dotnet|redist|crashpad|"
    r"unitycrashhandler|beinstall|battleye|easyanticheat|ue4prereq|"
    r"physx|msvc|oalinst|xnafx|directx|ndp|windowsdesktop|aspnet)",
    re.I,
)


def _pick_game_exe(folder):
    """Главный .exe в папке игры: мусор отброшен, самый крупный — первый.

    Возвращает [лучший] (ноль ручных действий); если .exe нет — [].
    Глубина ≤3, лимит 2000 файлов — без зависаний на огромных деревьях.
    """
    folder = Path(folder)
    exes = []
    base_depth = len(folder.parts)
    seen = 0
    try:
        for root, dirs, files in os.walk(folder):
            if len(Path(root).parts) - base_depth > 3:
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs
                       if d not in EXCLUDE_DIRS and not d.startswith(".")]
            for fn in files:
                seen += 1
                if seen > 2000:
                    break
                if fn.lower().endswith(".exe"):
                    exes.append(Path(root) / fn)
            if seen > 2000:
                break
    except (PermissionError, OSError):
        pass
    if not exes:
        return []
    good = [p for p in exes if not _JUNK_EXE_RE.match(p.name)]
    pool = good or exes

    def _size(p):
        try:
            return p.stat().st_size
        except OSError:
            return 0

    pool.sort(key=_size, reverse=True)
    return [pool[0]]


# ── Поиск игр по всем корням («Диск D», съёмные тома, рабочие столы) ──────

# Системные/служебные каталоги, которые не сканируем (в т.ч. на NTFS-томах).
_SCAN_SKIP_DIRS = set(EXCLUDE_DIRS) | {
    "System Volume Information", "$RECYCLE.BIN", "$Recycle.Bin",
    "lost+found", "proc", "sys", "dev", "run", "boot", "etc", "usr",
    "var", "lib", "lib64", "sbin",
    # drive_c/windows — системные exe Wine, не игры (скан drive_c бутылки).
    "windows",
}

# Кэш результатов сканирования (список Path). Живёт в модуле до refresh=True.
_scan_cache = None


def _mount_roots():
    """Существующие точки монтирования съёмных томов (без root)."""
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    roots = [Path("/mnt")]
    if user:
        roots += [Path("/media/" + user), Path("/run/media/" + user)]
    else:
        roots += [Path("/media"), Path("/run/media")]
    return [r for r in roots if r.is_dir()]


def _xdg_desktop():
    """Рабочий стол по XDG (xdg-user-dir DESKTOP); None если утилиты нет."""
    exe = shutil.which("xdg-user-dir")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "DESKTOP"], capture_output=True,
                           text=True, timeout=3)
        p = Path(r.stdout.strip()).expanduser()
        if r.returncode == 0 and p.is_dir():
            return p
    except Exception as e:
        debug.dbg_exc(e, "launcher/xdg-desktop")
    return None


def game_search_roots():
    """Все корни поиска игр. Лаунчер может лежать ГДЕ УГОДНО — корни от его
    расположения не зависят: приоритетные папки + рабочие столы (XDG/рус/англ)
    + «Диск D/Д/_D/_Д» на каждом столе + worlds.find_disk_d() + тома
    /mnt, /media/$USER, /run/media/$USER. Дедуп по resolve(), только живые.
    """
    from modules import worlds
    from modules.config import DESKTOP_DIRS, PREFIXES_DIR
    seen = set()
    roots = []

    def add(p):
        if p is None:
            return
        try:
            p = Path(p)
            if not p.is_dir():
                return
            key = str(p.resolve())
        except (OSError, RuntimeError):
            return
        if key not in seen:
            seen.add(key)
            roots.append(p)

    for p in PRIORITY_DIRS:
        add(p)
    # Игры, установленные репаками в per-game бутылки: их drive_c не входит
    # в PRIORITY_DIRS (там только общий префикс) — без них scan/find не
    # видят установленную игру.
    try:
        for pref in PREFIXES_DIR.glob("*"):
            add(pref / "drive_c")
    except OSError:
        pass
    desks = list(DESKTOP_DIRS)
    xdg = _xdg_desktop()
    if xdg is not None:
        desks.append(xdg)
    for d in desks:
        add(d)
    labels = ("Диск D", "Диск Д", "Диск_D", "Диск_Д",
              "Disk D", "Disk_D", "_D", "_Д", "D")
    low_labels = {"диск d", "диск д", "диск_d", "диск_д",
                  "disk d", "disk_d", "_d", "_д"}
    for d in desks:
        if not d.is_dir():
            continue
        for label in labels:
            add(d / label)
        try:
            for f in d.iterdir():
                try:
                    if f.is_dir() and f.name.lower().strip() in low_labels:
                        add(f)
                except OSError:
                    continue
        except OSError:
            pass
    add(worlds.find_disk_d())
    add(HOME / "Диск D")
    add(HOME / "Диск Д")
    for r in _mount_roots():
        add(r)
    return roots


def scan_games(refresh=False):
    """Папки с играми во всех корнях: главный .exe через _pick_game_exe.

    Глубина ≤10; системные/служебные и dot-каталоги пропускаются; недоступные
    точки не роняют скан. Папка только с установщиками пропускается, но её
    подпапки обходятся. Результат кэшируется в модуле до refresh=True.
    """
    global _scan_cache
    if _scan_cache is not None and not refresh:
        return list(_scan_cache)
    found = []
    seen_exe = set()
    for root in game_search_roots():
        base_depth = len(root.parts)
        try:
            for cur, dirs, files in os.walk(root):
                depth = len(Path(cur).parts) - base_depth
                if depth > 10:
                    dirs[:] = []
                    continue
                dirs[:] = [d for d in dirs
                           if d not in _SCAN_SKIP_DIRS and not d.startswith(".")]
                good = [f for f in files
                        if f.lower().endswith(".exe") and not _JUNK_EXE_RE.match(f)]
                if not good:
                    continue
                for p in _pick_game_exe(Path(cur)):
                    try:
                        key = str(p.resolve())
                    except (OSError, RuntimeError):
                        key = str(p)
                    if key not in seen_exe:
                        seen_exe.add(key)
                        found.append(p)
                if depth > 0:
                    dirs[:] = []  # игра найдена — вглубь её папки не идём
        except (PermissionError, OSError) as e:
            debug.dbg_exc(e, "launcher/scan-games")
            continue
    # Стабильный порядок: readdir ФС произволен, иначе «games 1» запускал бы
    # разные игры на разных машинах/после сброса ПК. Сортируем детерминированно.
    found.sort(key=lambda p: (p.parent.name.lower(), p.name.lower(), str(p)))
    _scan_cache = list(found)
    return list(found)


def find_exe(name):
    import sys
    name = _clean_path_input(name)
    if not name:
        return []
    p = Path(name).expanduser()
    # Относительный путь (games/Portal/Hdbfi.exe, ./game.exe) — пробуем
    # от текущей папки, прежде чем искать по имени в приоритетных каталогах.
    if not p.is_absolute() and ("/" in name or name.startswith(".")
                                or p.suffix.lower() in SUPPORTED_EXT):
        rel = Path.cwd() / p
        if rel.exists():
            p = rel
    if p.is_absolute():
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXT:
            return [p]
        # Папка игры: главный .exe выбираем сами (без установщиков/редистов)
        if p.is_dir():
            return _pick_game_exe(p)
        # без расширения: может быть уже скачанный нативный бинарник
        # (например ~/prism/.../PrismLauncher) — проверяем до перебора .exe
        if not p.suffix:
            if p.is_file() and os.access(p, os.X_OK):
                return [p]
            for ext in SUPPORTED_EXT:
                candidate = Path(str(p) + ext)
                if candidate.is_file():
                    return [candidate]
        return []
    target_name = Path(name.lower().strip()).name
    targets = set()
    if target_name.endswith(SUPPORTED_EXT):
        targets.add(target_name)
    else:
        for ext in SUPPORTED_EXT:
            targets.add(target_name + ext)
    for base in game_search_roots():
        if base.exists():
            sys.stdout.write(f"\r  ищу в {base}...                    ")
            sys.stdout.flush()
            res = scan_dir(base, targets, max_depth=5)
            if res:
                print()
                return res
    sys.stdout.write(f"\r  ищу в {HOME}...                    ")
    sys.stdout.flush()
    res = scan_dir(HOME, targets, max_depth=3)
    print()
    return res


def _tts_say(text):
    if not state.USE_TTS_NOTIFY:
        return
    spd = shutil.which("spd-say")
    if not spd:
        return
    try:
        subprocess.Popen([spd, text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        debug.dbg_exc(e, "launcher")
def _build_cmd(path, use_gm, wine_bin=None, allow_gamescope=True, allow_maxfps=True):
    wb = str(wine_bin or WINE_BIN)
    suffix = path.suffix.lower()
    if suffix == ".lnk":
        base_cmd = [wb, "start", "/unix", str(path)]
    elif suffix == ".msi":
        base_cmd = [wb, "msiexec", "/i", str(path)]
    else:
        base_cmd = [wb, str(path)]

    # ISSkin-установщик (Inno Setup): тихая установка пропускает мастер со
    # скином, которому нужен недоступный MFC42. Пометка per-exe из autofix.
    if suffix == ".exe":
        from modules import autofix
        if autofix.get_fixes(path).get("inno_silent"):
            if autofix._mfc42_installed(path):
                # MFC42 доставлен поздним фиксом — скиновый мастер снова рабочий.
                autofix.set_fix(path, "inno_silent", False)
            else:
                base_cmd += ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]

    if use_gm:
        base_cmd = ["gamemoderun"] + base_cmd

    if state.USE_GAMESCOPE and allow_gamescope:
        from modules import gamescope as gs_mod
        gs = gs_mod.find_gamescope()
        if not gs:
            gs = gs_mod.download_gamescope(silent=False)
        if gs:
            fsr = getattr(state, "USE_GAMESCOPE_FSR", False)
            tearing = bool(getattr(state, "MAXFPS_MODE", "")) and allow_maxfps and gs_mod.supports_flag(gs)
            base_cmd = [gs] + gs_mod.build_wrapper(base_cmd, fsr=fsr, tearing=tearing)
        else:
            warn("gamescope не найден и portable не скачался — запускаю без него")
            hint(gs_mod.admin_hint())

    if state.USE_MANGOHUD:
        from modules.mangohud import detect_mangohud
        mh = detect_mangohud()
        if mh and Path(mh).name == "mangohud":
            base_cmd = [mh] + base_cmd
    return base_cmd


def _wait_early(proc, seconds=2.0):
    """Код возврата, если процесс умер за первые секунды; None — ещё жив."""
    try:
        return proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        return None


def _drain_and_close(proc, logf):
    """Дочитывает вывод умершего процесса в лог и закрывает файл."""
    try:
        if proc.stdout is not None:
            for line in proc.stdout:
                try:
                    logf.write(line)
                except (OSError, ValueError):
                    break
    except Exception as e:
        debug.dbg_exc(e, "launch/drain")
    try:
        logf.close()
    except Exception:
        pass


def _gs_failure_hint(log_path):
    """Первая содержательная строка stderr gamescope + подсказка о частых причинах."""
    line = None
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            for l in f:
                s = l.strip()
                if not s:
                    continue
                low = s.lower()
                if any(k in low for k in ("gamescope", "fuse", "backend", "failed to",
                                          "cannot", "no such file", "error while loading",
                                          "wl_display", "drm", "lib")):
                    line = s
                    break
    except Exception as e:
        debug.dbg_exc(e, "launcher/gs-hint")
    if line:
        err(f"gamescope: {line[:200]}")
    hint("Частые причины: AppImage без FUSE, бэкенд сессии (X11/Wayland), отсутствующие библиотеки.")


def _finalize_game(path, name, log_path, start_time, rc, missing_pkgs):
    """Вызывается из фонового потока когда игра завершилась."""
    gamestate.unregister(name)
    post_launch()
    _taken_names.discard(name)
    duration = time.time() - start_time
    # ok если игра прожила достаточно долго; ранний выход с кодом 0 — тоже падение
    status = "ok" if duration >= OK_RUN_SECONDS else "crash"
    if missing_pkgs:
        warn(f"Во время игры не хватало библиотек: {', '.join(sorted(missing_pkgs))}. "
             f"Введи: fonts / winetricks-фиксы, затем перезапусти.")
    update_history(path, status=status, duration=duration)
    if status == "ok":
        ok(f"Игра '{name}' завершилась ({gamestate.fmt_elapsed(start_time)} в игре).")
        _tts_say(f"{path.stem} закрылась")
    else:
        warn(f"Игра '{name}' завершилась за {duration:.1f} с — похоже, упала "
             f"(код {rc}).")
        hint(f"Лог: {log_path}")
        try:
            show_log(log_path, lines=30)
        except Exception as e:
            debug.dbg_exc(e, "finalize/show_log")
        _tts_say(f"{path.stem} завершилась с ошибкой")
        from modules import autofix
        if autofix.try_maxfps_rollback(path, log_path, rc):
            return
        if getattr(state, "AUTOFIX_GAMES", False):
            try:
                if autofix.maybe_inno_empty_log_fallback(path, log_path):
                    return
                # Краш ПОЗЖЕ ранних 2 с с заглушенным логом (WINEDEBUG=-all):
                # автофикс слеп — в логе нет err:-строк. Один повтор с логом
                # Wine, как на раннем выходе; guard общий (_winedbg_retried).
                # rc==0 не трогаем: быстрый успешный тихий установщик не
                # должен запускаться повторно.
                try:
                    _logtxt = log_path.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    _logtxt = ""
                if (rc != 0 and not meaningful_log_lines(_logtxt)
                        and str(path) not in _winedbg_retried):
                    _winedbg_retried.add(str(path))
                    warn("Лог заглушен WINEDEBUG=-all — один повтор с логом Wine (+seh,+loaddll).")
                    launch(path, _winedbg="+seh,+loaddll")
                    return
                autofix.try_autofix(path, log_path)
            except Exception as e:
                debug.dbg_exc(e, "_finalize_game/autofix")


def _watch_game(proc, logf, path, name, log_path, start_time):
    """Фоновый поток: читает вывод игры в лог пока процесс жив."""
    missing_pkgs = set()
    crashed = False   # чтение stdout упало — код возврата получить нельзя
    try:
        for line in proc.stdout:
            try:
                logf.write(line)
                logf.flush()
            except (OSError, ValueError):
                pass
            shown = filter_line(line)
            if shown is not None:
                try:
                    sys.stdout.write(shown)
                    sys.stdout.flush()
                except Exception as e:
                    debug.dbg_exc(e, "launcher")
            try:
                for pkg in detect_missing_libs(line):
                    missing_pkgs.add(pkg)
            except Exception as e:
                debug.dbg(f"detect_missing_libs: {e}")
    except Exception as e:
        debug.dbg_exc(e, f"_watch_game/{name}")
        crashed = True
    try:
        rc = proc.wait(timeout=10)
    except Exception:
        rc = -1
    finally:
        try:
            logf.close()
        except Exception as e:
            debug.dbg_exc(e, "launcher")
    if crashed and rc == 0:
        # Код 0 мог быть недостоверным (процесс ещё жив, вывод потерян) —
        # не засчитываем «успех», чтобы история не врала о статусе игры.
        rc = -1
    try:
        _finalize_game(path, name, log_path, start_time, rc, missing_pkgs)
    except Exception as e:
        debug.dbg_exc(e, "_finalize_game")


def _is_elf_binary(path):
    """Настоящий ли это исполняемый ELF-файл (нативный Linux-бинарник)?"""
    try:
        with open(path, "rb") as f:
            return f.read(4) == b"\x7fELF"
    except OSError:
        return False


def launch(path, engine=None, _winedbg=None):
    """Запуск игры в фоновом режиме: терминал сразу свободен для команд.

    engine="native" — запускать бинарник напрямую (Prism Launcher и другие
    Linux-приложения). Без явного указания движок определяется сам: файл
    без wine-расширения (.exe/.lnk/.msi), который является ELF или AppRun
    portable-архива, запускается НАПРЯМУЮ; раньше он попадал в `wine <файл>`
    и «открыться» не мог.
    """
    try:
        from modules.installer_preflight import maybe_preflight
        maybe_preflight(path)
    except Exception as e:
        debug.dbg_exc(e, "launch/installer-preflight")
    suffix = path.suffix.lower()
    if engine is None and suffix not in SUPPORTED_EXT:
        if _is_elf_binary(path) or path.name == "AppRun":
            engine = "native"
    if engine == "native":
        if not os.access(path, os.X_OK):
            try:
                path.chmod(path.stat().st_mode | 0o111)
                hint("Дописал флаг исполнения (+x) на бинарнике")
            except OSError as e:
                debug.dbg_exc(e, "launch/native-chmod")
        cmd = [str(path)]
        if shutil.which("gamemoderun") and gamemode_available():
            settings = load_settings()
            if settings.get("use_gamemode", False):
                cmd = ["gamemoderun"] + cmd
        env = None
        # Portable-сборки Prism (AppImage-подобные) могут требовать FUSE —
        # предупреждаем заранее, как это делает check_host_deps для Wine.
        if path.name == "AppRun":
            import subprocess as _sp
            has_fuse = (_sp.run(["bash", "-c", "test -e /dev/fuse"]).returncode == 0
                        or shutil.which("squashfuse") is not None)
            if not has_fuse:
                warn("Для portable AppRun нужен FUSE: sudo apt install fuse libfuse2")
        log_path = get_log_path(path)
        name = _unique_name(path.stem)
        _taken_names.add(name)
        info(f"Движок: {BOLD}нативный Linux{RESET} (без Wine)")
        info(f"Запускаю: {path}")
        hint(f"Лог: {log_path}")
        print()
        _tts_say(f"Запускаю {path.stem}")
        start_time = time.time()
        try:
            logf = open(log_path, "w", encoding="utf-8", errors="replace")
        except OSError as e:
            err(f"Не могу создать лог: {e}")
            return
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(path.parent), env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, encoding="utf-8", errors="replace",
            )
        except Exception as e:
            debug.dbg_exc(e, "launch/native-Popen")
            err(f"Ошибка запуска: {e}")
            try:
                logf.close()
            except OSError:
                pass
            _taken_names.discard(name)
            update_history(path, status="crash", duration=time.time() - start_time)
            return
        gamestate.register(name, proc, path, log=log_path)
        t = threading.Thread(target=_watch_game,
                             args=(proc, logf, path, name, log_path, start_time),
                             daemon=True, name=f"gamewatch-{name}")
        t.start()
        ok(f"Игра '{name}' запущена в фоне — терминал доступен.")
        hint("Команды: gamestatus, stopgame <имя|all>, waitgame <имя>, games")
        return
    active = gamestate.running()
    for name, g in sorted(active.items()):
        print(f"  {CYAN}[{name}]{RESET} идёт {gamestate.fmt_elapsed(g['start'])}")
    log_path = get_log_path(path)
    settings = load_settings()
    use_gm = settings.get("use_gamemode", False) and gamemode_available()
    info(f"Движок: {BOLD}Wine{RESET}")
    if use_gm:
        info(f"GameMode: {BOLD}включён{RESET}")
    info(f"Запускаю: {path}")
    hint(f"Лог: {log_path}")
    if not ensure_prefix(exe_path=path):
        warn("Префикс не готов")
    from modules.config import DXVK_DIR, WINE_ALT_BIN
    from modules import autofix
    fixes = autofix.get_fixes(path)
    dxvk_off = bool(fixes.get("dxvk_off"))
    dxvk_legacy = bool(fixes.get("dxvk_legacy")) and not dxvk_off
    wine_alt = bool(fixes.get("wine_alt"))
    sync_off = bool(fixes.get("sync_off"))
    maxfps_off = bool(fixes.get("maxfps_off"))
    allow_mf = not maxfps_off
    allow_gs = not bool(fixes.get("gamescope_off"))
    prefix = get_wine_env(exe_path=path)["WINEPREFIX"]
    from modules import download as _dl
    with _dl.hot_path():
        launch_problems = []
        if not dxvk_off:
            _s32_ok = (Path(prefix) / "drive_c" / "windows" / "system32").exists()
            if dxvk_legacy:
                # Per-game legacy: этой игре — DXVK 1.10.3 в её префикс;
                # глобальная ветка и другие игры не меняются.
                from modules.wine import download_dxvk
                if not download_dxvk(silent=True, legacy=True):
                    launch_problems.append("DXVK legacy 1.10.3 не скачался — игра пойдёт через wined3d (медленнее)")
                elif _s32_ok and not install_dxvk_to_wine(exe_path=path, legacy=True):
                    launch_problems.append("DXVK legacy не установился в префикс — игра пойдёт через wined3d (медленнее)")
            else:
                if not DXVK_DIR.exists():
                    # Первый запуск игры: DXVK раньше сам не скачивался вообще.
                    from modules.wine import download_dxvk
                    if not download_dxvk():
                        launch_problems.append("DXVK не скачался — игра пойдёт через wined3d (медленнее)")
                if DXVK_DIR.exists() and _s32_ok:
                    if not install_dxvk_to_wine(exe_path=path):
                        launch_problems.append("DXVK не установился в префикс — игра пойдёт через wined3d (медленнее)")
        # D3D12: авто-определение по импортам .exe -> VKD3D-Proton.
        # Fallback (парсинг не удался) — ставим и DXVK, и VKD3D (безопасно).
        try:
            from modules import d3d_detect
            from modules.config import VKD3D_DIR
            from modules.wine import install_vkd3d_to_wine, download_vkd3d
            pe = d3d_detect.detect(path)
            want_vkd3d = d3d_detect.needs_vkd3d(pe["imports"]) or not pe["ok"]
            s32 = Path(prefix) / "drive_c" / "windows" / "system32"
            if want_vkd3d and s32.exists():
                if not VKD3D_DIR.exists():
                    if not download_vkd3d():
                        launch_problems.append("VKD3D не скачался — D3D12-игра может не запуститься")
                if VKD3D_DIR.exists():
                    if not install_vkd3d_to_wine(exe_path=path):
                        launch_problems.append("VKD3D не установился в префикс — D3D12 может не заработать")
        except Exception as e:
            debug.dbg_exc(e, "launch/vkd3d-detect")
        # Авто-steamfix: exe импортирует steam_api*.dll, эмулятора рядом нет.
        try:
            from modules import d3d_detect as _dd
            from modules import goldberg
            _pe = _dd.detect(path)
            _steam = {i.lower() for i in _pe.get("imports", [])
                      if i.lower() in ("steam_api.dll", "steam_api64.dll")}
            if _steam and not goldberg.has_emulator(path.parent):
                info("Игра просит Steam (steam_api.dll) — ставлю эмулятор Goldberg…")
                _appid = fixes.get("steam_appid")
                if not _appid:
                    _appid = goldberg.detect_appid(path.parent, path)
                    if _appid == "480" and sys.stdin.isatty():
                        try:
                            _ans = input("Steam AppID игры (Enter — 480): ").strip()
                            if _ans.isdigit() and _ans.isascii():
                                _appid = _ans
                        except (EOFError, KeyboardInterrupt):
                            pass
                        autofix.set_fix(path, "steam_appid", _appid)
                _n = goldberg.install_for_exe(path, appid=_appid)
                if _n:
                    ok(f"Goldberg установлен ({_n} DLL) — запуск без Steam")
                else:
                    launch_problems.append("Goldberg не скачался — Steam-игра может не запуститься")
        except Exception as e:
            debug.dbg_exc(e, "launch/steamfix")
    if launch_problems:
        warn("Что не получилось подготовить:")
        for _pb in launch_problems:
            print(f"  • {_pb}")
    if dxvk_off:
        info("DXVK отключён для этой игры (автофикс: нет Vulkan)")
    elif dxvk_legacy:
        info("DXVK legacy 1.10.3 для этой игры (автофикс: Vulkan 1.1/1.2)")
    if wine_alt:
        info(f"Wine Staging для этой игры (автофикс: page fault): {WINE_ALT_BIN.name}")
    print()
    _tts_say(f"Запускаю {path.stem}")

    if maxfps_off:
        from modules.smooth import maxfps_active
        if maxfps_active():
            info("maxfps отключён для этой игры (прошлое раннее падение)")
    if not allow_gs:
        info("gamescope отключён для этой игры (прошлое раннее падение)")
    wine_env = smooth_env(use_dxvk=not dxvk_off, exe_path=path, allow_maxfps=allow_mf)
    if _winedbg:
        wine_env["WINEDEBUG"] = _winedbg
    if sync_off:
        wine_env["WINEESYNC"] = "0"
        wine_env["WINEFSYNC"] = "0"
        info("esync/fsync отключены для этой игры (автофикс: сбой синхронизации)")
    if state.USE_MANGOHUD:
        from modules.mangohud import detect_mangohud
        if not detect_mangohud():
            warn("MangoHud включён, но не найден — оверлей не появится")
            hint("Без root: hud dxvk on — счётчик FPS средствами DXVK")
    pre_launch()
    cmd = _build_cmd(path, use_gm, wine_bin=(WINE_ALT_BIN if wine_alt else None), allow_maxfps=allow_mf, allow_gamescope=allow_gs)
    debug.dbg(f"Launch: {cmd}")
    start_time = time.time()
    try:
        logf = open(log_path, "w", encoding="utf-8", errors="replace")
    except OSError as e:
        err(f"Не могу создать лог: {e}")
        post_launch()  # pre_launch уже поднял счётчик — возвращаем композитор
        return
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(path.parent), env=wine_env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, encoding="utf-8", errors="replace",
        )
    except Exception as e:
        debug.dbg_exc(e, "launch/Popen")
        err(f"Ошибка запуска: {e}")
        try:
            logf.close()
        except Exception as e:
            debug.dbg_exc(e, "launcher")
        post_launch()  # pre_launch уже поднял счётчик — возвращаем композитор
        update_history(path, status="crash", duration=time.time() - start_time)
        return
    # Ранняя проверка: процесс мог умереть за доли секунды (gamescope,
    # отсутствующая DLL). Не рапортуем «запущена», пока не убедились.
    used_gs = bool(state.USE_GAMESCOPE) and cmd and "gamescope" in str(cmd[0]).lower()
    early_rc = _wait_early(proc)
    if early_rc is not None and used_gs:
        _drain_and_close(proc, logf)
        warn(f"gamescope умер сразу (код {early_rc}) — один повтор БЕЗ gamescope.")
        try:
            autofix.mark_gamescope_off(path, f"раннее падение gamescope (код {early_rc})")
        except Exception as e:
            debug.dbg_exc(e, "launch/mark-gamescope-off")
        _gs_failure_hint(log_path)
        cmd = _build_cmd(path, use_gm, wine_bin=(WINE_ALT_BIN if wine_alt else None),
                         allow_gamescope=False, allow_maxfps=allow_mf)
        start_time = time.time()
        try:
            logf = open(log_path, "w", encoding="utf-8", errors="replace")
            proc = subprocess.Popen(
                cmd, cwd=str(path.parent), env=wine_env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, encoding="utf-8", errors="replace",
            )
        except Exception as e:
            debug.dbg_exc(e, "launch/retry-Popen")
            err(f"Ошибка запуска без gamescope: {e}")
            try:
                logf.close()
            except Exception:
                pass
            post_launch()
            update_history(path, status="crash", duration=time.time() - start_time)
            return
        early_rc = _wait_early(proc)
    if early_rc is not None:
        _drain_and_close(proc, logf)
        post_launch()
        err(f"Игра '{path.stem}' завершилась сразу (код {early_rc}).")
        show_log(log_path, lines=30)
        try:
            _logtxt = log_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            _logtxt = ""
        if (wine_env.get("WINEDEBUG") == "-all" and not meaningful_log_lines(_logtxt)
                and str(path) not in _winedbg_retried):
            _winedbg_retried.add(str(path))
            warn("Лог заглушен WINEDEBUG=-all — один повтор с логом Wine (+seh,+loaddll).")
            try:
                launch(path, _winedbg="+seh,+loaddll")
            except Exception as e:
                debug.dbg_exc(e, "launch/winedbg-retry")
            return
        update_history(path, status="crash", duration=time.time() - start_time)
        if getattr(state, "AUTOFIX_GAMES", False):
            try:
                from modules import autofix
                # Установщик со скином часто умирает за первые 2 с с пустым
                # логом — тихий фолбек нужен и на раннем выходе, не только
                # в _finalize_game (иначе /VERYSILENT никогда не включится).
                if autofix.maybe_inno_empty_log_fallback(path, log_path):
                    return
                autofix.try_autofix(path, log_path)
            except Exception as e:
                debug.dbg_exc(e, "launch/early-autofix")
        return
    if proc.stdout is None:
        # крайне маловероятно; фиксируем как обычный фоновый процесс без лога
        try:
            logf.close()
        except Exception:
            pass
        name = _unique_name(path.stem)
        gamestate.register(name, proc, path, log=log_path)
        _taken_names.add(name)
        ok(f"Игра '{name}' запущена в фоне. Команды: gamestatus, stopgame, waitgame")
        return
    name = _unique_name(path.stem)
    _taken_names.add(name)
    gamestate.register(name, proc, path, log=log_path)
    t = threading.Thread(target=_watch_game, args=(proc, logf, path, name, log_path, start_time),
                         daemon=True, name=f"gamewatch-{name}")
    t.start()
    # KWin: точечная блокировка композитинга окном игры (без глобального
    # отключения и без попапа). Окно появляется не сразу — цикл до 30 с.
    try:
        start_compositor_blocker(proc)
    except Exception as e:
        debug.dbg_exc(e, "launch/compositor-blocker")
    ok(f"Игра '{name}' запущена в фоне — терминал доступен.")
    hint("Команды: gamestatus, stopgame <имя|all>, waitgame <имя>, games")
