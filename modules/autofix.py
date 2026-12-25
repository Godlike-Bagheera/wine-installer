"""Автопочинка игр по логу краша: DLL/winetricks, DXVK off/legacy, Wine staging.

План строится из лога (RULES + Unity swapchain-хвост + Player.log игры),
хранится per-exe в WINE_DIR/gamefixes.json и применяется при следующем
запуске (launcher.launch читает get_fixes). Один автоперезапуск на exe за
сессию (try_autofix/_retried) + персистентный счётчик autofix_tries (максимум
3 попытки на игру) — без вечных циклов. Подсказки plan["hints"] (steamfix)
печатаются, но НЕ применяются автоматически.
"""
import re
import json
import time
from pathlib import Path
from modules import debug, state
from modules.colors import ok, info, warn, fix, hint
from modules.config import WINE_DIR, WINE_ALT_BIN, WINE_ALT_MIRRORS
from modules.download import download_file

GAMEFIXES_FILE = WINE_DIR / "gamefixes.json"

# Inno Setup со скином ISSkin: и строка Wine import_dll, и сам диалог Inno.
_INNO_ISSKIN_RX = re.compile(r"(?:import_dll|cannot import dll)[^\n]*isskinu?\.dll", re.I)
# Любой скиновый мастер Inno (ISSkin/botva2/isbass): тихая установка обходит скин.
_INNO_SKIN_RX = re.compile(r"(?:import_dll|cannot import dll)[^\n]*(?:isskinu?|botva2|isbass)\.dll", re.I)
# Inno Setup репаки с botva2/isbass (скиновый мастер): verbs недоказаны — только hint.
_INNO_BOTVA_RX = re.compile(r"(?:import_dll|cannot import dll)[^\n]*(?:botva2|isbass)\.dll", re.I)
# SREP-репаки (R.G. Mechanics и др.): собственный распаковщик srep.inside/freearc,
# не Inno/ISSkin. Под Wine не ставятся; innoextract их архивы не читает.
_SREP_LOG_RX = re.compile(r"srep\.inside|srep\.exe|freearc|broken compressed data", re.I)
_RG_MECHANICS_RX = re.compile(r"r\.?\s*g\.?\s*mechanics", re.I)
SREP_HINT = ("Репак с SREP-распаковщиком (R.G. Mechanics и т.п.) под Wine не ставится: "
             "ни MFC42, ни /VERYSILENT, ни innoextract не помогут. Возьми репак другого "
             "класса (Inno Setup) или установи игру на Windows и перенеси готовую папку.")


def srep_repack(exe_path=None, text=None):
    """SREP-репак: по логу (srep.inside/freearc/broken compressed data) или
    по пути игры (папка R.G. Mechanics). MFC42//VERYSILENT/innoextract не лечат."""
    if text and _SREP_LOG_RX.search(text):
        return True
    return bool(exe_path and _RG_MECHANICS_RX.search(str(exe_path)))

# regex лога -> действие: verbs (winetricks) | dxvk_off | wine_alt.
RULES = [
    (re.compile(r"d3dx9_\d+\.dll", re.I),                       ("verbs", ["d3dx9"])),
    (re.compile(r"d3dx10_\d+\.dll", re.I),                      ("verbs", ["d3dx10"])),
    (re.compile(r"d3dx11_\d+\.dll", re.I),                      ("verbs", ["d3dx11"])),
    (re.compile(r"d3dcompiler_\d+\.dll", re.I),                 ("verbs", ["d3dcompiler_43", "d3dcompiler_47"])),
    (re.compile(r"msvcp140|vcruntime140|api-ms-win-crt", re.I), ("verbs", ["vcrun2019"])),
    (re.compile(r"msvcp120|msvcr120", re.I),                    ("verbs", ["vcrun2013"])),
    (re.compile(r"msvcp110|msvcr110", re.I),                    ("verbs", ["vcrun2012"])),
    (re.compile(r"msvcp100|msvcr100", re.I),                    ("verbs", ["vcrun2010"])),
    (re.compile(r"xaudio2_\d+\.dll", re.I),                     ("verbs", ["xact"])),
    (re.compile(r"xinput(?:1_[34]|9_1_0)\.dll", re.I),           ("verbs", ["xinput"])),
    (re.compile(r"concrt140|vcomp140|vcruntime140_1", re.I),      ("verbs", ["vcrun2019"])),
    (re.compile(r"x3daudio1_\d+\.dll", re.I),                   ("verbs", ["xact"])),
    (re.compile(r"OpenAL32\.dll", re.I),                        ("verbs", ["openal"])),
    (re.compile(r"quartz\.dll", re.I),                          ("verbs", ["quartz"])),
    (re.compile(r"mfplat|mfreadwrite|mferror|media foundation", re.I), ("verbs", ["mf"])),
    (re.compile(r"mfc42\.dll", re.I),                           ("verbs", ["mfc42"])),
    # Inno Setup + скин ISSkin (репаки): isskin.dll требует нативный MFC42.
    (_INNO_ISSKIN_RX,                                           ("verbs", ["mfc42"])),
    (re.compile(r"msvcp140\.dll|vcruntime140\.dll", re.I),      ("verbs", ["vcrun2015"])),
    (re.compile(r"msvcr100\.dll", re.I),                        ("verbs", ["vcrun2010"])),
    (re.compile(r"msvcr90\.dll", re.I),                         ("verbs", ["vcrun2008"])),
    (re.compile(r"msvcp80|msvcr80", re.I),                      ("verbs", ["vcrun2005"])),
    (re.compile(r"riched20\.dll", re.I),                        ("verbs", ["riched20"])),
    (re.compile(r"vkCreateInstance|no suitable vulkan|dxvk fail|failed to create.*vulkan|vulkan.*not.*supported", re.I), ("dxvk_off",)),
    (re.compile(r"unhandled page fault|page fault on (read|write)", re.I), ("wine_alt",)),
    (re.compile(r"esync.*fail|fsync.*fail|futex_waitv.*fail|fsync: .*error|esync: .*error", re.I), ("sync_off",)),
]

_retried = set()

# Сколько раз ВСЕГО (персистентно, между сессиями) пробуем автофикс одной игры.
AUTOFIX_MAX_TRIES = 3

_SWAPCHAIN_RX = re.compile(r"swapchain", re.I)
_STEAM_DLL_RX = re.compile(r"steam_api(?:64)?\.dll", re.I)
_ERR_CTX_RX = re.compile(r"import_dll|not found|missing|failed|fail|error|err:", re.I)
_UNITY_TAIL_LINES = 15


def unity_swapchain_crash(text):
    """Unity-краш сразу после создания D3D11/DXGI swapchain.

    Признак: swapchain есть в логе И в последних ~15 строках — лог обрывается
    на warn-строках DXVK, игра умерла до первого кадра. Healthy-лог (swapchain
    в начале, дальше много строк работы) — False.
    """
    if not text or not _SWAPCHAIN_RX.search(text):
        return False
    lines = [ln for ln in text.splitlines() if ln.strip()]
    tail = lines[-_UNITY_TAIL_LINES:]
    return any(_SWAPCHAIN_RX.search(ln) for ln in tail)


def unity_player_log(exe_path):
    """Свежий Unity Player.log в префиксе игры (LocalLow/<Company>/<Game>) или None."""
    try:
        from modules import prefix
        pref = Path(prefix.get_prefix_path(exe_path))
        logs = [p for p in (pref / "drive_c" / "users").glob("*/AppData/LocalLow/*/*/Player.log")
                if p.is_file()]
        if not logs:
            return None
        return max(logs, key=lambda p: p.stat().st_mtime)
    except Exception as e:
        debug.dbg_exc(e, "autofix/unity-player-log")
        return None


def _load_all():
    if not GAMEFIXES_FILE.exists():
        return {}
    try:
        data = json.loads(GAMEFIXES_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as e:
        debug.dbg_exc(e, "autofix/load")
        return {}


def _save_all(data):
    try:
        WINE_DIR.mkdir(parents=True, exist_ok=True)
        state.atomic_write_text(GAMEFIXES_FILE, json.dumps(data, ensure_ascii=False, indent=2))
    except Exception as e:
        debug.dbg_exc(e, "autofix/save")


def _key(exe_path):
    """Единый ключ per-game фиксов: resolve(), как у префикса (get_prefix_path).

    Иначе игра, запущенная через симлинк ~/games и по реальному пути с D,
    имела бы РАЗНЫЕ ключи, и пометки gamescope_off/maxfps_off/steam_appid не
    действовали бы при другом представлении пути (игра снова падала).
    """
    return str(Path(exe_path).resolve())


def get_fixes(exe_path):
    """Сохранённые фиксы для exe (verbs/dxvk_off/wine_alt) или {}."""
    return _load_all().get(_key(exe_path), {})


def plan_from_log(log_path):
    """План фиксов по тексту лога: {verbs:[...], dxvk_off, wine_alt}."""
    plan = {"verbs": [], "dxvk_off": False, "wine_alt": False, "sync_off": False,
            "dxvk_legacy": False, "hints": []}
    try:
        p = Path(log_path)
        if not p.exists():
            return plan
        text = p.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        debug.dbg_exc(e, "autofix/plan_from_log")
        return plan
    for rx, action in RULES:
        if not rx.search(text):
            continue
        if action[0] == "verbs":
            for v in action[1]:
                if v not in plan["verbs"]:
                    plan["verbs"].append(v)
        elif action[0] == "dxvk_off":
            # Vulkan 1.1/1.2 жив, но DXVK 2.x на нём падает -> legacy-ветка
            # 1.10.3 вместо полного отключения. Версия None/1.0/1.3+ -> off.
            api = None
            try:
                from modules import prefix
                api = prefix.vulkan_api_version()
            except Exception as e:
                debug.dbg_exc(e, "autofix/vulkan-api")
            if api is not None and (1, 1) <= api < (1, 3):
                plan["dxvk_legacy"] = True
            else:
                plan["dxvk_off"] = True
        elif action[0] == "wine_alt":
            plan["wine_alt"] = True
        elif action[0] == "sync_off":
            plan["sync_off"] = True
    if unity_swapchain_crash(text):
        # Unity умирает сразу после swapchain — обычно не хватает
        # d3dcompiler_47 / свежего VC++ runtime.
        for v in ("d3dcompiler_47", "vcrun2019"):
            if v not in plan["verbs"]:
                plan["verbs"].append(v)
    for ln in text.splitlines():
        if _STEAM_DLL_RX.search(ln) and _ERR_CTX_RX.search(ln):
            plan["hints"].append(
                "В логе не хватает steam_api.dll/steam_api64.dll — введи: steamfix <игра> "
                "(Goldberg скачается сам)")
            break
    for ln in text.splitlines():
        if _INNO_BOTVA_RX.search(ln):
            plan["hints"].append(
                "Установщик Inno Setup с botva2/isbass.dll (репак): скиновый мастер может не открыться — "
                "запусти setup.exe /VERYSILENT /SUPPRESSMSGBOXES или распакуй репак innoextract")
            break
    if inno_isskin_crash(text):
        plan["hints"].append(
            "Установщик Inno Setup со скином ISSkin: нужен MFC42 (winetricks mfc42). "
            "Если cabextract/сеть недоступны — запусти setup.exe /VERYSILENT "
            "/SUPPRESSMSGBOXES (мастер со скином не создаётся) или распакуй innoextract")
    if _SREP_LOG_RX.search(text):
        plan["hints"].append(SREP_HINT)
    return plan


def inno_isskin_crash(text):
    """Inno Setup со скином ISSkin не загрузил isskin.dll (нет нативного MFC42)."""
    return bool(_INNO_ISSKIN_RX.search(text or ""))


def is_inno_setup(exe_path):
    """Inno Setup по маркеру в теле exe, а не по имени setup.exe: установщики
    других движков (NSIS/Steam) не получают тихих Inno-аргументов. Маркер
    'Inno Setup Setup Data' — ANSI в overlay-заголовке, версия — UTF-16 в ресурсах."""
    try:
        with open(exe_path, "rb") as f:
            blob = f.read(8 * 1024 * 1024)
        return b"Inno Setup" in blob or "Inno Setup".encode("utf-16-le") in blob
    except OSError:
        return False


def maybe_inno_empty_log_fallback(exe_path, log_path):
    """Inno-установщик умер с пустым/шумовым логом (скин не оставил строк):
    один тихий перезапуск (/VERYSILENT) — мастер со скином не создаётся.
    Пометка inno_silent сама ограничивает повтор: при следующем падении
    перезапуска уже нет, разбор идёт по логу тихой установки."""
    try:
        p = Path(exe_path)
        if p.suffix.lower() != ".exe" or not is_inno_setup(p):
            return False
        if get_fixes(p).get("inno_silent"):
            return False
        key = _key(p)
        if key in _retried:
            return False
        try:
            text = Path(log_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        from modules import launcher
        if launcher.meaningful_log_lines(text):
            return False
        _retried.add(key)
        set_fix(p, "inno_silent", True)
        warn("Inno-установщик упал с пустым логом — пробую тихую установку (/VERYSILENT).")
        info("Перезапускаю установщик тихо...")
        launcher.launch(p)
        return True
    except Exception as e:
        debug.dbg_exc(e, "autofix/inno-empty-log")
        return False


def _mfc42_installed(exe_path):
    """Нативный mfc42.dll уже лежит в префиксе игры (winetricks сработал)."""
    try:
        from modules import prefix
        win = Path(prefix.get_prefix_path(exe_path)) / "drive_c" / "windows"
        return any((win / d / "mfc42.dll").exists() for d in ("syswow64", "system32"))
    except Exception as e:
        debug.dbg_exc(e, "autofix/mfc42-check")
        return False


def _maybe_inno_silent(exe_path, log_path):
    """Скиновый установщик Inno (ISSkin/botva2/isbass) упал — помечаем ТОЛЬКО
    этот exe на тихую установку: мастер со скином не создаётся, скиновая dll
    не грузится. Игры пометку не получают."""
    try:
        text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        debug.dbg_exc(e, "autofix/inno-silent-log")
        return False
    if not _INNO_SKIN_RX.search(text or ""):
        return False
    if _INNO_ISSKIN_RX.search(text) and _mfc42_installed(exe_path):
        return False
    set_fix(exe_path, "inno_silent", True)
    warn("Скиновый мастер Inno упал — следующий запуск тихий (/VERYSILENT).")
    if srep_repack(exe_path, text):
        hint(SREP_HINT)
    else:
        hint("Не подойдёт тихая установка — распакуй репак innoextract и запускай игру напрямую.")
    return True


def _log_decision(exe_path, plan):
    """Журнал решений автофикса: append в LOG_DIR/autofix_decisions.log (для debugreport)."""
    try:
        from modules.config import LOG_DIR
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        silent = bool(get_fixes(exe_path).get("inno_silent"))
        verbs = ",".join(plan.get("verbs", [])) or "-"
        line = (f"[{stamp}] exe={exe_path} verbs={verbs} "
                f"inno_silent={silent} hints={len(plan.get('hints', []))}\n")
        with open(LOG_DIR / "autofix_decisions.log", "a", encoding="utf-8") as f:
            f.write(line)
    except Exception as e:
        debug.dbg_exc(e, "autofix/decision-log")


def _has_fixes(plan):
    # hints НЕ считаются фиксом: подсказка печатается, но не плодит перезапуски.
    return bool(plan and (plan.get("verbs") or plan.get("dxvk_off")
                          or plan.get("wine_alt") or plan.get("sync_off")
                          or plan.get("dxvk_legacy")))


def _install_verbs(verbs):
    """VC++ 14.x: vcrun2019 покрывает 2015/2017 (один runtime 14.x).

    Старый verb после нового падает («newer version already installed») и
    роняет весь батч winetricks — msvcp140.dll не должен ставить оба.
    """
    out = list(verbs)
    if "vcrun2019" in out:
        out = [v for v in out if v not in ("vcrun2015", "vcrun2017")]
    return out


def apply_plan(exe_path, plan):
    """Сохраняет per-exe фиксы и применяет winetricks-verbs / Wine staging.

    dxvk_off/wine_alt запоминаются и применяются при запуске (launcher.launch).
    """
    if not _has_fixes(plan):
        return False
    key = _key(exe_path)
    data = _load_all()
    cur = data.get(key, {})
    verbs = list(cur.get("verbs", []))
    for v in plan.get("verbs", []):
        if v not in verbs:
            verbs.append(v)
    cur["verbs"] = verbs
    cur["dxvk_off"] = bool(cur.get("dxvk_off")) or bool(plan.get("dxvk_off"))
    cur["wine_alt"] = bool(cur.get("wine_alt")) or bool(plan.get("wine_alt"))
    cur["sync_off"] = bool(cur.get("sync_off")) or bool(plan.get("sync_off"))
    cur["dxvk_legacy"] = bool(cur.get("dxvk_legacy")) or bool(plan.get("dxvk_legacy"))
    data[key] = cur
    _save_all(data)
    if plan.get("verbs"):
        try:
            from modules.winetricks import download_winetricks, install_via_winetricks
            if download_winetricks():
                _verbs = _install_verbs(plan["verbs"])
                fix(f"Автофикс DLL: {', '.join(_verbs)}")
                install_via_winetricks(_verbs, set(), exe_path=exe_path)
            else:
                warn("winetricks не скачан — DLL-фикс пропущен")
        except Exception as e:
            debug.dbg_exc(e, "autofix/winetricks")
    if plan.get("wine_alt"):
        try:
            if WINE_ALT_BIN.exists() and WINE_ALT_BIN.stat().st_size > 50 * 1024 * 1024:
                ok(f"Wine Staging уже есть: {WINE_ALT_BIN}")
            else:
                info("Скачиваю Wine Staging (фоллбэк при page fault)...")
                from modules.download import github_asset_sha256
                _alt_sha = github_asset_sha256(WINE_ALT_MIRRORS[-1][1])
                if download_file(WINE_ALT_MIRRORS, WINE_ALT_BIN, "Wine Staging",
                                 min_size_mb=50, sha256=_alt_sha):
                    try:
                        WINE_ALT_BIN.chmod(0o755)
                    except OSError as e:
                        debug.dbg_exc(e, "autofix/chmod")
                    ok("Wine Staging скачан")
                else:
                    warn("Wine Staging не скачан — фоллбэк недоступен")
        except Exception as e:
            debug.dbg_exc(e, "autofix/wine_alt")
    if plan.get("dxvk_legacy"):
        try:
            from modules import wine as wine_mod
            ok("Vulkan 1.1/1.2 — этой игре поставлю DXVK legacy 1.10.3 (глобальная ветка не меняется)")
            # Per-game: качаем legacy-кэш, DLL в префикс поставит launcher.
            # Не cmd_dxvk("legacy"): он переключает ветку ГЛОБАЛЬНО для всех игр.
            wine_mod.download_dxvk(silent=True, legacy=True)
        except Exception as e:
            debug.dbg_exc(e, "autofix/dxvk-legacy")
    if plan.get("dxvk_off"):
        ok("DXVK будет отключён для этой игры (нет Vulkan)")
    if plan.get("sync_off"):
        ok("esync/fsync будут отключены для этой игры (сбой синхронизации)")
    return True


_maxfps_rolled = set()


def set_fix(exe_path, key, value):
    """Запоминает per-game значение (например steam_appid) в gamefixes.json."""
    k = _key(exe_path)
    data = _load_all()
    cur = data.get(k, {})
    cur[key] = value
    data[k] = cur
    _save_all(data)


def mark_maxfps_off(exe_path, reason):
    """Помечает игру: агрессивный maxfps ей больше не применяется."""
    key = _key(exe_path)
    data = _load_all()
    cur = data.get(key, {})
    cur["maxfps_off"] = True
    cur["maxfps_off_reason"] = reason
    data[key] = cur
    _save_all(data)


def mark_gamescope_off(exe_path, reason):
    """Помечает игру: gamescope для неё больше не используется (раннее падение)."""
    key = _key(exe_path)
    data = _load_all()
    cur = data.get(key, {})
    cur["gamescope_off"] = True
    cur["gamescope_off_reason"] = reason
    data[key] = cur
    _save_all(data)


def try_maxfps_rollback(exe_path, log_path, rc):
    """Игра с активным maxfps упала рано -> отключаем агрессивное ДЛЯ НЕЁ,
    сообщаем и один раз перезапускаем без него."""
    from modules import smooth
    if not smooth.maxfps_active():
        return False
    key = _key(exe_path)
    if get_fixes(exe_path).get("maxfps_off"):
        return False
    if key in _maxfps_rolled:
        return False
    _maxfps_rolled.add(key)
    mark_maxfps_off(exe_path, f"раннее падение (код {rc})")
    warn(f"maxfps мог уронить '{Path(exe_path).stem}' — отключаю агрессивные флаги ДЛЯ ЭТОЙ ИГРЫ.")
    hint("Игра помечена: максимум FPS ей больше не применяется.")
    try:
        from modules import launcher
        info("Перезапускаю без агрессивного maxfps...")
        launcher.launch(Path(exe_path))
        return True
    except Exception as e:
        debug.dbg_exc(e, "autofix/maxfps-rollback")
        return False


def _tries_count(exe_path):
    """Персистентный счётчик применений автофикса для игры (0 по умолчанию)."""
    try:
        return int(get_fixes(exe_path).get("autofix_tries", 0))
    except (TypeError, ValueError):
        return 0


def _bump_tries(exe_path):
    key = _key(exe_path)
    data = _load_all()
    cur = data.get(key, {})
    cur["autofix_tries"] = _tries_count(exe_path) + 1
    data[key] = cur
    _save_all(data)


def _print_plan(plan):
    """Короткий план по-русски перед применением — видно, что будет сделано."""
    parts = []
    if plan.get("verbs"):
        parts.append("winetricks: " + ", ".join(plan["verbs"]))
    if plan.get("dxvk_legacy"):
        parts.append("DXVK legacy 1.10.3 (Vulkan 1.1/1.2)")
    if plan.get("dxvk_off"):
        parts.append("DXVK off (wined3d/OpenGL)")
    if plan.get("wine_alt"):
        parts.append("Wine Staging")
    if plan.get("sync_off"):
        parts.append("esync/fsync off")
    info("План автофикса: " + "; ".join(parts))


def try_autofix(exe_path, log_path):
    """Один автоперезапуск на exe за сессию: применяет план и перезапускает.

    Анти-цикл: персистентный счётчик autofix_tries в gamefixes.json — после
    AUTOFIX_MAX_TRIES попыток для одной игры автофикс больше не применяется.
    """
    key = _key(exe_path)
    if key in _retried:
        return False
    plan = plan_from_log(log_path)
    # Unity: настоящая причина краша часто в Player.log игры, а не в stdout Wine.
    try:
        plog = unity_player_log(exe_path)
        if plog is not None:
            pplan = plan_from_log(plog)
            for v in pplan.get("verbs", []):
                if v not in plan["verbs"]:
                    plan["verbs"].append(v)
            for h in pplan.get("hints", []):
                if h not in plan["hints"]:
                    plan["hints"].append(h)
            plan["hints"].append(f"Unity Player.log (причина краша игры): {plog}")
    except Exception as e:
        debug.dbg_exc(e, "autofix/player-log")
    for h in plan.get("hints", []):
        hint(h)
    if not _has_fixes(plan):
        # Скиновый Inno (botva2/isbass, ISSkin без MFC42): verbs в плане нет
        # (не доказаны), но тихая установка обходит скиновый мастер. Раньше
        # такой лог давал только hint, и установщик навсегда оставался без
        # /VERYSILENT. Один перезапуск; повтор ограничивает пометка inno_silent
        # (как в фолбеке пустого лога), счётчик autofix_tries не растёт.
        if key not in _retried and not get_fixes(exe_path).get("inno_silent"):
            if _maybe_inno_silent(exe_path, log_path):
                _retried.add(key)
                _log_decision(exe_path, plan)
                try:
                    from modules import launcher
                    info("Перезапускаю установщик тихо (без скинового мастера)...")
                    launcher.launch(Path(exe_path))
                    return True
                except Exception as e:
                    debug.dbg_exc(e, "autofix/inno-silent-relaunch")
        return False
    tries = _tries_count(exe_path)
    if tries >= AUTOFIX_MAX_TRIES:
        warn(f"Автофикс '{Path(exe_path).stem}': уже {tries} попытки — нужен ручной разбор.")
        hint(f"Лог: {log_path}")
        return False
    _retried.add(key)
    _bump_tries(exe_path)
    fix(f"Автофикс по логу: {Path(log_path).name}")
    _print_plan(plan)
    apply_plan(exe_path, plan)
    _maybe_inno_silent(exe_path, log_path)
    _log_decision(exe_path, plan)
    try:
        from modules import launcher
        info("Перезапускаю игру с применёнными фиксами...")
        launcher.launch(Path(exe_path))
        return True
    except Exception as e:
        debug.dbg_exc(e, "autofix/relaunch")
        return False
