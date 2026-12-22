"""Help, process_input, диагностика, main."""
import os
import sys
import subprocess
import re
from pathlib import Path
from modules import state, debug
from modules.colors import (
    ok, info, warn, err, hint, sep,
    CYAN, BOLD, GREEN, YELLOW, BLUE, RESET,
)
from modules.config import (
    HOME, WINE_BIN, WINE_PREFIX, DXVK_DIR, DXVK_LEGACY_DIR, WINETRICKS_BIN, ARIA2C_BIN,
    DEBUG_LOG, EXPECTED_COMMANDS, CURRENT_VERSION,
)
from modules.settings import (
    load_history, show_history_menu,
    load_settings, save_settings, apply_settings,
)
from modules.launcher import (
    launch, find_exe, stop_all_games, _find_native_launcher, _safe_int,
    cmd_game_status, cmd_stopgame, cmd_waitgame, cmd_games_list,
)
from modules.java import find_java, cmd_install_java
from modules.minecraft import (
    cmd_minecraft, setup_fabulously_optimized, setup_optifine,
    setup_prism, setup_legacy, cmd_fo_autofix,
    cmd_mc_server,
)
from modules.modpacks import cmd_optpacks
from modules.commands import (
    cmd_debug, cmd_debugreport, cmd_reset, cmd_vulkan, cmd_verify,
    cmd_update, cmd_desktop, cmd_log, cmd_settings, cmd_bin,
    cmd_steamfix, cmd_download,
    cmd_export, cmd_gpu_temp, cmd_free_games,
    cmd_selfupdate, cmd_cleanup,
)
from modules.winetricks import cmd_fonts, download_winetricks
from modules.gamemode import cmd_gamemode
from modules.worlds import cmd_save_worlds, cmd_load_worlds, cmd_worlds_menu
from modules.shaders import cmd_shaders
from modules import gamestate
from modules.mcdoctor import cmd_mc_doctor
from modules.smooth import cmd_smooth, cmd_game_doctor
from modules.netcheck import cmd_netcheck
from modules import autofix
from modules import torrent as torrent_mod
from modules.prefix import get_wine_env
from modules.wine import create_runexe
from modules.debug import rotate_old_logs
from modules.art import print_art
from modules.config import ARIA2C_MIRRORS, MIN_ARIA2C_SIZE, BIN_DIR
from modules.download import try_download_manual


def _setup_readline():
    """Автодополнение путей по Tab в input(). Только Unix (Linux/macOS)."""
    try:
        import readline  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        # На Windows модуля нет — тихо выходим, автодополнение не работает
        return

    from modules.config import PRIORITY_DIRS

    def completer(text, state):
        if "/" in text:
            return None
        candidates = []
        for base in PRIORITY_DIRS + [Path.cwd()]:
            if not base.exists():
                continue
            try:
                for f in base.iterdir():
                    if f.name.lower().startswith(text.lower()):
                        candidates.append(f.name)
            except Exception as e:
                debug.dbg_exc(e, "ui")
        candidates = sorted(set(candidates))
        if state < len(candidates):
            return candidates[state]
        return None

    try:
        readline.set_completer(completer)          # type: ignore[attr-defined]
        readline.parse_and_bind("tab: complete")   # type: ignore[attr-defined]
        readline.set_completer_delims(" \t\n")     # type: ignore[attr-defined]
    except Exception as e:
        debug.dbg_exc(e, "ui")
def _help_frame():
    title = f"  Команды v{CURRENT_VERSION}"
    width = max(len(title), len("  Wine Installer + Game Launcher")) + 2
    border = "═" * width
    print(f"{BOLD}╔{border}╗")
    print(f"║{title.ljust(width)}║")
    print(f"╚{border}╝{RESET}")


def cmd_doctor():
    from modules.doctor import run_doctor
    return run_doctor()


def cmd_bootstrap(arg=""):
    from modules.bootstrap import run_bootstrap
    info("Бутстрап: проверяю и докачиваю Wine/DXVK/VKD3D...")
    run_bootstrap()
    return True


def print_help():
    _help_frame()
    from modules.help import render_short
    render_short(COMMAND_REGISTRY, ARGS_COMMANDS, EXIT_COMMANDS)


def cmd_help(arg=""):
    from modules import help as help_mod
    a = (arg or "").strip().lower()
    if a in ("all", "все", "всё"):
        _help_frame()
        help_mod.render(COMMAND_REGISTRY, ARGS_COMMANDS, EXIT_COMMANDS)
    elif a in help_mod.CATEGORIES:
        help_mod.render_category(a, COMMAND_REGISTRY, ARGS_COMMANDS, EXIT_COMMANDS)
    elif a:
        help_mod.render_search(a, COMMAND_REGISTRY, ARGS_COMMANDS, EXIT_COMMANDS)
    else:
        print_help()
    return True


def cmd_fix(arg=""):
    a = (arg or "").strip().lower()
    sub = a.split()[0] if a else ""
    if sub == "dxvk":
        from modules.wine import cmd_dxvk
        return cmd_dxvk()
    if sub == "vkd3d":
        from modules.wine import cmd_vkd3d
        return cmd_vkd3d()
    if sub == "verify":
        return cmd_verify()
    if sub == "doctor":
        return cmd_game_doctor()
    hint("fix dxvk | fix vkd3d | fix verify | fix doctor — починка/диагностика")
    return True


def check_all_commands():
    """EXPECTED_COMMANDS против реестра COMMAND_REGISTRY/ARGS_COMMANDS.

    Сверка по данным, а не по исходнику process_input (антипаттерн с
    inspect.getsource убран): каждая ожидаемая команда должна быть ключом
    одного из двух реестров. Команды выхода (EXIT_COMMANDS) обрабатываются
    process_input до разбора реестра — в реестре их нет, но они не «потеряны».
    """
    try:
        missing = [c for c in EXPECTED_COMMANDS
                   if c not in COMMAND_REGISTRY and c not in ARGS_COMMANDS
                   and c not in EXIT_COMMANDS]
        if missing:
            warn(f"Потеряны команды: {missing}")
        else:
            debug.dbg(f"Все {len(EXPECTED_COMMANDS)} команд обрабатываются")
    except Exception as e:
        debug.dbg_exc(e, "check_all_commands")


# ─────────────────────────────────────────────────────────────────────
#  РЕЕСТР КОМАНД (dict вместо цепочки if/elif):
#  нормализованное имя/синоним -> handler.
#  Точные команды — в COMMAND_REGISTRY; команды с аргументом — в ARGS_COMMANDS
#  (ключ в начале строки, хвост передаётся аргументом).
#  check_all_commands и тесты сверяют с этим реестром EXPECTED_COMMANDS —
#  без inspect.getsource(process_input).
#  ВАЖНО: handlers берутся по имени модуля (ui.cmd_stopgame(...)), а не по
#  прямой ссылке — тогда monkeypatch в тестах продолжает работать.
# ─────────────────────────────────────────────────────────────────────
COMMAND_REGISTRY = {
    # ── точные команды (без аргумента) ──
    "debugreport": cmd_debugreport, "отладка": cmd_debugreport,
    "bootstrap": cmd_bootstrap,
    "doctor": cmd_doctor, "здоровье": cmd_doctor,
    "minecraft": lambda a="": cmd_minecraft(), "майнкрафт": lambda a="": cmd_minecraft(),
    "fo": lambda a="": setup_fabulously_optimized(),
    "майнкрафт fo": lambda a="": setup_fabulously_optimized(),
    "minecraft fo": lambda a="": setup_fabulously_optimized(),
    "optpacks": lambda a="": cmd_optpacks(),
    "сборки": lambda a="": cmd_optpacks(),
    "майнкрафт сборки": lambda a="": cmd_optpacks(),
    "minecraft optpacks": lambda a="": cmd_optpacks(),
    "fo-autofix": lambda a="": cmd_fo_autofix(), "foautofix": lambda a="": cmd_fo_autofix(),
    "фо-автофикс": lambda a="": cmd_fo_autofix(),
    # «автофикс» — починка игры (как английский autofix в справке),
    # FO-диагностика остаётся на «фо-автофикс»/fo-autofix
    "автофикс": lambda a="": _cmd_autofix(),
    "mc-doctor": lambda a="": cmd_mc_doctor(), "mcdoctor": lambda a="": cmd_mc_doctor(),
    "game-doctor": lambda a="": cmd_game_doctor(), "доктор": lambda a="": cmd_game_doctor(),
    "autofix": lambda a="": _cmd_autofix(), "автофиксигр": lambda a="": _cmd_autofix(),
    "selfupdate": lambda a="": cmd_selfupdate(), "самообновление": lambda a="": cmd_selfupdate(),
    "netcheck": lambda a="": cmd_netcheck(), "сеть": lambda a="": cmd_netcheck(),
    "cleanup": lambda a="": cmd_cleanup(), "очистка": lambda a="": cmd_cleanup(),
    "mc-server": lambda a="": cmd_mc_server(), "mcserver": lambda a="": cmd_mc_server(),
    "optifine": lambda a="": setup_optifine(), "оф": lambda a="": setup_optifine(),
    "майнкрафт optifine": lambda a="": setup_optifine(),
    "minecraft optifine": lambda a="": setup_optifine(),
    "prism": lambda a="": setup_prism(), "майнкрафт prism": lambda a="": setup_prism(),
    "minecraft prism": lambda a="": setup_prism(),
    "legacy": lambda a="": setup_legacy(), "майнкрафт legacy": lambda a="": setup_legacy(),
    "minecraft legacy": lambda a="": setup_legacy(),
    "saveworlds": lambda a="": cmd_save_worlds(), "сохранитьмиры": lambda a="": cmd_save_worlds(),
    "миры на диск": lambda a="": cmd_save_worlds(), "worlds-save": lambda a="": cmd_save_worlds(),
    "loadworlds": lambda a="": cmd_load_worlds(), "загрузитьмиры": lambda a="": cmd_load_worlds(),
    "миры с диска": lambda a="": cmd_load_worlds(), "worlds-load": lambda a="": cmd_load_worlds(),
    "worlds": lambda a="": cmd_worlds_menu(), "миры": lambda a="": cmd_worlds_menu(),
    "дискd": lambda a="": cmd_worlds_menu(), "диск d": lambda a="": cmd_worlds_menu(),
    "fonts": lambda a="": cmd_fonts(), "шрифты": lambda a="": cmd_fonts(),
    "gamemode": lambda a="": cmd_gamemode(),
    "vulkan": lambda a="": cmd_vulkan(), "вулкан": lambda a="": cmd_vulkan(),
    "verify": lambda a="": cmd_verify(), "проверка": lambda a="": cmd_verify(),
    "update": lambda a="": cmd_update(), "обновить": lambda a="": cmd_update(),
    "history": lambda a="": show_history_menu(), "история": lambda a="": show_history_menu(),
    "reset": lambda a="": cmd_reset(), "сброс": lambda a="": cmd_reset(),
    "log": lambda a="": cmd_log(), "лог": lambda a="": cmd_log(),
    "bin": lambda a="": cmd_bin(), "утилиты": lambda a="": cmd_bin(),
    "install-java": lambda a="": cmd_install_java(), "java": lambda a="": cmd_install_java(),
    "gpu-temp": lambda a="": cmd_gpu_temp(), "gtemp": lambda a="": cmd_gpu_temp(),
    "темп": lambda a="": cmd_gpu_temp(),
    "freegames": lambda a="": cmd_free_games(), "free": lambda a="": cmd_free_games(),
    "free-games": lambda a="": cmd_free_games(), "фри": lambda a="": cmd_free_games(),
    "gamestatus": lambda a="": cmd_game_status(),
    "состояниеигр": lambda a="": cmd_game_status(),
    "статусигр": lambda a="": cmd_game_status(),
    "vkd3d": lambda a="": _cmd_vkd3d(), "d3d12": lambda a="": _cmd_vkd3d(),
    "quiet": lambda a="": _cmd_quiet(), "тихо": lambda a="": _cmd_quiet(),
}


def _cmd_dxvk(a=""):
    from modules.wine import cmd_dxvk
    cmd_dxvk(a)


def _cmd_vkd3d():
    from modules.wine import cmd_vkd3d
    cmd_vkd3d()


def _cmd_quiet():
    state.QUIET_MODE = not state.QUIET_MODE
    s = load_settings()
    s["quiet_mode"] = state.QUIET_MODE
    save_settings(s)
    ok(f"Тихий режим {'вкл' if state.QUIET_MODE else 'выкл'}")


def _cmd_autofix(a=""):
    from modules.settings import load_history
    from modules.config import LOG_DIR
    data = load_history()
    last = data.get("last_game")
    if not last:
        warn("Нет истории запусков — нечего чинить.")
        hint("Запусти игру, затем: autofix")
        return
    exe = Path(last)
    stem = re.sub(r"[^\w\-]", "_", exe.stem)[:40]
    logs = []
    if LOG_DIR.exists():
        logs = sorted(LOG_DIR.glob(f"{stem}_*.log"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
    if not logs:
        warn(f"Лог для {exe.name} не найден — запусти игру заново.")
        return
    log_path = logs[0]
    info(f"План автофикса по логу: {log_path}")
    plan = autofix.plan_from_log(log_path)
    for h in plan.get("hints", []):
        hint(h)
    if not autofix._has_fixes(plan):
        ok("В логе нет известных проблем — автофикс не требуется.")
        return
    autofix.apply_plan(exe, plan)
    ok("Фиксы применены. Перезапусти игру (или !!).")


def _cmd_stopgame(a=""):
    cmd_stopgame(a)


def _cmd_waitgame(a=""):
    cmd_waitgame(a)


def _cmd_shaders(a=""):
    cmd_shaders(a)


def _cmd_desktop(a=""):
    cmd_desktop(a)


def _cmd_steamfix(a=""):
    cmd_steamfix(a)


def _cmd_download(a=""):
    cmd_download(a)


def _cmd_torrent(a=""):
    torrent_mod.cmd_torrent(a)


def _cmd_hud(a=""):
    from modules.mangohud import cmd_hud
    cmd_hud(a)


def _cmd_maxfps(a=""):
    from modules.commands_extra import cmd_maxfps
    cmd_maxfps(a)


# Команды с аргументом: ключ в начале строки, хвост — аргумент handler'у.
# Обёртки (_cmd_*) нужны, чтобы monkeypatch в тестах (ui.cmd_stopgame = ...)
# продолжал работать: ссылка берётся в момент вызова, а не в момент импорта.
ARGS_COMMANDS = {
    # games/игры: без аргумента — нуларный вызов (контракт test_fixes),
    # с аргументом передаём его (номер игры / «скан»).
    "games": lambda a="": cmd_games_list(a) if a else cmd_games_list(),
    "игры": lambda a="": cmd_games_list(a) if a else cmd_games_list(),
    "help": cmd_help, "?": cmd_help, "помощь": cmd_help, "справка": cmd_help,
    "fix": cmd_fix,
    "settings": cmd_settings, "настройки": cmd_settings,
    "debug": cmd_debug,
    "stopgame": _cmd_stopgame, "остановитьигру": _cmd_stopgame, "стопигра": _cmd_stopgame,
    "waitgame": _cmd_waitgame, "ждатьигру": _cmd_waitgame,
    "shaders": _cmd_shaders, "шейдеры": _cmd_shaders, "шейдер": _cmd_shaders,
    "export": cmd_export, "экспорт": cmd_export,
    "desktop": _cmd_desktop, "ярлык": _cmd_desktop,
    "steamfix": _cmd_steamfix,
    "download": _cmd_download, "скачать": _cmd_download,
    "smooth": cmd_smooth, "плавно": cmd_smooth,
    "torrent": _cmd_torrent, "торрент": _cmd_torrent,
    "hud": _cmd_hud, "mangohud": _cmd_hud,
    "dxvk": _cmd_dxvk,
    "maxfps": _cmd_maxfps, "turbo": _cmd_maxfps, "макс": _cmd_maxfps, "максимум": _cmd_maxfps,
    "fps": _cmd_maxfps, "фпс": _cmd_maxfps,
}

# Выход из REPL
EXIT_COMMANDS = ("exit", "quit", "q", "выход")


def resolve_command(low):
    """(handler, arg) по нормализованной строке ввода или (None, None)."""
    if low in COMMAND_REGISTRY:
        return COMMAND_REGISTRY[low], ""
    for key in ARGS_COMMANDS:
        if low == key or low.startswith(key + " "):
            return ARGS_COMMANDS[key], low[len(key):].strip()
    # префиксные exact-команды (как в прежнем startswith-разборе)
    for key in ("gamestatus", "состояниеигр", "статусигр"):
        if low.startswith(key):
            return COMMAND_REGISTRY[key], ""
    # русские синонимы могут быть написаны слитно с аргументом: "стопигра mine"
    nospace = low.replace(" ", "")
    for key in ("остановитьигру", "стопигра", "ждатьигру"):
        if nospace.startswith(key) and len(nospace) > len(key):
            # Ключ может быть написан с пробелами внутри («остановить игру X»):
            # low.find(key) тогда -1 и хвост резался посреди слова. Считаем,
            # сколько символов исходной строки съедают len(key) не-пробелов.
            consumed = 0
            seen = 0
            for ch in low:
                if seen == len(key):
                    break
                consumed += 1
                if ch != " ":
                    seen += 1
            tail = low[consumed:].strip()
            return ARGS_COMMANDS[key], tail
    return None, None


def process_input(name, last_exe):
    low = name.lower().strip()
    if not low:
        return last_exe, True
    if low in EXIT_COMMANDS:
        return last_exe, False
    handler, args = resolve_command(low)
    if handler is not None:
        # desktop/steamfix раньше требовали, что строка НЕ начинается с "/":
        # «/home/user/desktop game.exe» — это путь к игре, а не команда.
        first = low.split(maxsplit=1)[0] if low else ""
        if first in ("desktop", "ярлык", "steamfix") and name.startswith("/"):
            pass  # падаем в поиск игры ниже
        elif low in ("desktop", "ярлык") and not args:
            warn("desktop <имя.exe>")
            return last_exe, True
        else:
            handler(args)
            return last_exe, True
    if low == "!!":
        if not last_exe:
            warn("Нет истории")
            return last_exe, True
        path = Path(last_exe)
        if not path.exists():
            err(f"Файл не существует: {path}")
            return last_exe, True
        launch(path)
        return str(path), True
    num = _safe_int(low) if low.isdigit() else None
    if num is not None:
        data = load_history()
        games = data.get("games", [])
        if 1 <= num <= len(games):
            path = Path(games[num - 1]["path"])
            if not path.exists():
                err(f"Файл не существует: {path}")
                return last_exe, True
            launch(path)
            return str(path), True
        err(f"Нет игры #{num}")
        return last_exe, True
    # Нативные Linux-лаунчеры (Prism и др.): их обычный поиск ниже ищет
    # только *.exe/*.lnk/*.msi, поэтому «PrismLauncher» после успешной
    # загрузки выдавал «не найден». Ищем точное имя среди исполняемых
    # файлов PRISM_DIR и запускаем БЕЗ Wine.
    if not name.startswith("/") and Path(name).suffix.lower() not in \
            (".exe", ".lnk", ".msi"):
        native = _find_native_launcher(low)
        if native is not None:
            launch(native, engine="native")
            return str(native), True
    info(f"Ищу '{name}'...")
    results = find_exe(name)
    if not results:
        err(f"'{name}' не найден.")
        return last_exe, True
    if len(results) == 1:
        chosen = results[0]
    else:
        for i, r in enumerate(results, 1):
            print(f"  {i}) {r}")
        try:
            idx = int(input("Номер: ").strip()) - 1
            if 0 <= idx < len(results):
                chosen = results[idx]
            else:
                err("Неверный номер")
                return last_exe, True
        except (ValueError, KeyboardInterrupt):
            err("Отменено")
            return last_exe, True
    launch(chosen)
    return str(chosen), True


def print_diagnostics():
    sep()
    info(f"{BOLD}Диагностика системы{RESET}")
    print()
    items = [
        ("Wine AppImage", WINE_BIN.exists(),
         f"{WINE_BIN.stat().st_size//1024//1024 if WINE_BIN.exists() else 0} МБ"),
        ("DXVK", DXVK_DIR.exists() or DXVK_LEGACY_DIR.exists(), ""),
        ("Префикс", (WINE_PREFIX / "drive_c").exists(), ""),
        ("winetricks", WINETRICKS_BIN.exists(),
         f"{WINETRICKS_BIN.stat().st_size//1024 if WINETRICKS_BIN.exists() else 0} КБ"),
        ("aria2c", ARIA2C_BIN.exists(),
         f"{ARIA2C_BIN.stat().st_size//1024//1024 if ARIA2C_BIN.exists() else 0} МБ"),
    ]
    for name, exists, extra in items:
        if exists:
            ok(f"{name}: {extra}" if extra else f"{name}: OK")
        else:
            if name == "Префикс":
                hint(f"{name}: не создан (появится при первом запуске игры)")
            else:
                warn(f"{name}: отсутствует")
    java_bin, java_home, java_status = find_java()
    if java_home:
        ok(f"Java GUI: {java_home}")
    else:
        warn(f"Java: {java_status}")
        hint(f"Хочешь поставить OptiFine? Введи: {CYAN}install-java{RESET}")
    if state.DEBUG_MODE:
        ok(f"Дебаг: включён → {DEBUG_LOG}")
    print()


def main():
    # ASCII-арт из ascii-art.txt
    print_art(CYAN)
    title1 = f"  Wine Installer + Game Launcher  v{CURRENT_VERSION}"
    title2 = "  Wine + DXVK + Minecraft + Debug + JDK"
    width = max(len(title1), len(title2)) + 2
    border = "═" * width
    print(f"{BLUE}╔{border}╗")
    print(f"║{title1.ljust(width)}║")
    print(f"║{title2.ljust(width)}║")
    print(f"╚{border}╝{RESET}\n")

    # Настройки → state.* ДО ротации: LOG_KEEP_DAYS и QUIET_MODE уже действуют
    apply_settings()

    # Ротация старых логов (живой debug.log защищён внутри rotate_old_logs)
    try:
        rotate_old_logs()
    except Exception as e:
        debug.dbg_exc(e, "rotate_old_logs")

    # Tab-автодополнение путей
    _setup_readline()

    debug.dbg("=" * 60)
    debug.dbg(f"ЗАПУСК v{CURRENT_VERSION}, DEBUG={state.DEBUG_MODE}, argv={sys.argv}")
    check_all_commands()
    if state.DEBUG_MODE:
        info(f"Дебаг включён → {DEBUG_LOG}")
        print()
    if not check_disk_space():
        sys.exit(1)
    # Зависимости хоста (fuse/X11/Vulkan) — объясняем отказ Wine заранее
    try:
        check_host_deps()
    except Exception as e:
        debug.dbg_exc(e, "main/check_host_deps")
    ensure_bin_tools()
    create_runexe()
    from modules.bootstrap import run_bootstrap
    sep()
    run_bootstrap()
    sep()
    if WINE_BIN.exists() and os.access(WINE_BIN, os.X_OK):
        info("Проверяю Wine...")
        try:
            result = subprocess.run([str(WINE_BIN), "--version"], env=get_wine_env(),
                                    capture_output=True, text=True, timeout=30)
            out = (result.stdout + result.stderr).strip()
            if result.returncode == 0 and "wine" in out.lower():
                ok(f"Wine: {out.splitlines()[0]}")
            else:
                warn("Wine не отвечает — игры могут не запускаться; проверь: verify")
        except Exception as e:
            debug.dbg_exc(e, "main/wine-version")
            warn(f"Wine: {e} — проверь: verify")
    else:
        warn("Wine не установлен — игры не запустятся без него; повтори: bootstrap")
    print_diagnostics()
    print_help()
    sep()
    print(f"{GREEN}Готово!{RESET} Пиши игру или команду.")
    if state.DEBUG_MODE:
        hint("Дебаг вкл. При проблеме: `debugreport`")
    print()
    last_exe = load_history().get("last_game")
    while True:
        show_history_menu()
        # Статус активных фоновых игр над приглашением
        active = gamestate.running()
        for line in gamestate.status_lines():
            print(line)
        prompt = (f"{YELLOW}Игра [{len(active)} игр(ы) в фоне]> {RESET}"
                  if active else f"{YELLOW}Игра > {RESET}")
        try:
            name = input(prompt).strip()
        except (KeyboardInterrupt, EOFError):
            print()
            break
        try:
            last_exe, cont = process_input(name, last_exe)
        except KeyboardInterrupt:
            print()
            continue
        except Exception as e:
            debug.dbg_exc(e, "main/process_input")
            err(f"Ошибка: {e}")
            continue
        if not cont:
            break
        print()
    # Exit-guard: при выходе останавливаем все активные фоновые игры
    try:
        stop_all_games()
    except Exception as e:
        debug.dbg_exc(e, "main/stop_all_games")
    print(f"\n{GREEN}Пока!{RESET}")
    debug.dbg("Завершение")


def check_host_deps():
    """Проверка зависимостей хоста перед попыткой скачать/запустить Wine.

    Даёт понятное объяснение, почему Wine может не заработать, ДО того как
    пользователь увидит невнятный «Wine не отвечает». Ничего критичного не
    блокирует (продолжаем запуск), кроме явного отсутствия fuse — без него
    AppImage в принципе не смонтируется.
    """
    import shutil
    problems = []
    # FUSE для монтирования AppImage (Wine/DXVK скачиваются как .AppImage)
    has_fuse = (shutil.which("fuse") is not None
                or Path("/dev/fuse").exists()
                or shutil.which("squashfuse") is not None
                or shutil.which("appimagetool") is not None)
    if not has_fuse:
        problems.append(("FUSE", "нет /dev/fuse и утилит fuse/squashfuse — "
                         "AppImage не смонтируется",
                         "sudo apt install fuse libfuse2"))
    # Дисплейный сервер (Wine GUI требует X11 или Wayland)
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        problems.append(("X11/Wayland", "переменные DISPLAY/WAYLAND_DISPLAY пусты — "
                         "графические игры не откроют окно",
                         "запусти из графической сессии"))
    # Vulkan-драйвер (нужен DXVK)
    try:
        r = subprocess.run(["vulkaninfo", "--summary"], capture_output=True,
                           text=True, timeout=8)
        vk_ok = r.returncode == 0 and "deviceName" in (r.stdout + r.stderr)
    except Exception as e:
        debug.dbg_exc(e, "check_host_deps/vulkaninfo")
        vk_ok = False
    if not vk_ok:
        problems.append(("Vulkan", "vulkaninfo не найден или нет устройств — "
                         "DXVK не заработает",
                         "пакеты mesa-vulkan-drivers / nvidia-vulkan / vulkan-tools"))
    if problems:
        sep()
        warn("Зависимости хоста:")
        for name, why, fix in problems:
            print(f"  {YELLOW}{name:12}{RESET} {why}")
            hint(f"Решение: {fix}")
        print()
    else:
        debug.dbg("check_host_deps: все зависимости на месте")
    return has_fuse


def check_disk_space():
    import shutil
    try:
        stat = shutil.disk_usage(HOME)
        free_gb = stat.free / 1024 / 1024 / 1024
        debug.dbg(f"Свободно {free_gb:.2f} ГБ")
        if free_gb < 1:
            err(f"Мало места: {free_gb:.2f} ГБ")
            return False
        return True
    except Exception as e:
        debug.dbg_exc(e, "check_disk_space")
        return True


def ensure_bin_tools():
    try:
        has_wt = WINETRICKS_BIN.exists() and WINETRICKS_BIN.stat().st_size > 100 * 1024
        has_ar = ARIA2C_BIN.exists() and ARIA2C_BIN.stat().st_size > 500 * 1024
    except OSError as e:
        debug.dbg_exc(e, "ensure_bin_tools/stat")
        warn(f"Не могу проверить утилиты ({e}) — пропускаю автозагрузку")
        return
    if not has_wt or not has_ar:
        info(f"{BOLD}Проверка утилит...{RESET}")
        if not has_wt:
            download_winetricks()
        if not has_ar:
            download_aria2c()


def download_aria2c():
    import shutil as sh
    if ARIA2C_BIN.exists() and ARIA2C_BIN.stat().st_size > MIN_ARIA2C_SIZE:
        return True
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    info("Скачиваю aria2c...")
    archive = None
    success = False
    for name, url in ARIA2C_MIRRORS:
        debug.dbg(f"aria2c: {name}")
        if url.endswith(".tar.gz"):
            archive = BIN_DIR / "aria2.tar.gz"
        elif url.endswith(".tar.bz2"):
            archive = BIN_DIR / "aria2.tar.bz2"
        else:
            continue
        if archive.exists():
            try:
                archive.unlink()
            except Exception as e:
                debug.dbg_exc(e, "ui")
        if try_download_manual(name, url, archive, silent=False):
            if archive.exists() and archive.stat().st_size > MIN_ARIA2C_SIZE:
                from modules.config import sha256_for
                want = sha256_for(url)
                if not want:
                    warn(f"aria2c: нет закреплённого SHA-256 для {name} — пропускаю зеркало")
                    try:
                        archive.unlink()
                    except OSError:
                        pass
                    continue
                if want:
                    import hashlib
                    got = hashlib.sha256(archive.read_bytes()).hexdigest()
                    if got != want:
                        warn(f"aria2c: SHA-256 не совпал ({name}) — удаляю битый архив")
                        try:
                            archive.unlink()
                        except OSError:
                            pass
                        continue
                success = True
                break
    if not success or archive is None:
        err("aria2c не скачался")
        return False
    try:
        tmp_dir = BIN_DIR / "aria2_extract"
        if tmp_dir.exists():
            sh.rmtree(tmp_dir)
        tmp_dir.mkdir(parents=True)
        # Единая безопасная распаковка проекта (фильтр опасных имён/ссылок),
        # а не голый extractall — архив приходит из внешнего зеркала.
        from modules import net
        net.safe_extract_tar(archive, tmp_dir)
        found = False
        for f in tmp_dir.rglob("aria2c"):
            if f.is_file():
                sh.copy2(f, ARIA2C_BIN)
                ARIA2C_BIN.chmod(0o755)
                found = True
                break
        sh.rmtree(tmp_dir, ignore_errors=True)
        try:
            archive.unlink()
        except Exception as e:
            debug.dbg_exc(e, "ui")
        if found:
            ok("aria2c установлен")
            return True
        err("В архиве нет aria2c")
        return False
    except Exception as e:
        debug.dbg_exc(e, "download_aria2c/extract")
        err(f"Распаковка: {e}")
        return False
