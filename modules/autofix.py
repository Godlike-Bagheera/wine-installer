"""Автопочинка игр по логу краша: DLL/winetricks, отключение DXVK, Wine staging.

План строится из лога (RULES), хранится per-exe в WINE_DIR/gamefixes.json и
применяется при следующем запуске (launcher.launch читает get_fixes). Один
автоперезапуск на exe за сессию (try_autofix/_retried) — без вечных циклов.
"""
import re
import json
from pathlib import Path
from modules import debug, state
from modules.colors import ok, info, warn, fix, hint
from modules.config import WINE_DIR, WINE_ALT_BIN, WINE_ALT_MIRRORS
from modules.download import download_file

GAMEFIXES_FILE = WINE_DIR / "gamefixes.json"

# regex лога -> действие: verbs (winetricks) | dxvk_off | wine_alt.
RULES = [
    (re.compile(r"d3dx9_\d+\.dll", re.I),                       ("verbs", ["d3dx9"])),
    (re.compile(r"d3dx10_\d+\.dll", re.I),                      ("verbs", ["d3dx10"])),
    (re.compile(r"d3dx11_\d+\.dll", re.I),                      ("verbs", ["d3dx11"])),
    (re.compile(r"d3dcompiler_\d+\.dll", re.I),                 ("verbs", ["d3dcompiler_43", "d3dcompiler_47"])),
    (re.compile(r"msvcp140|vcruntime140|api-ms-win-crt", re.I), ("verbs", ["vcrun2019"])),
    (re.compile(r"msvcp120|msvcr120", re.I),                    ("verbs", ["vcrun2013"])),
    (re.compile(r"msvcp100|msvcr100", re.I),                    ("verbs", ["vcrun2010"])),
    (re.compile(r"xaudio2_\d+\.dll", re.I),                     ("verbs", ["xact"])),
    (re.compile(r"OpenAL32\.dll", re.I),                        ("verbs", ["openal"])),
    (re.compile(r"quartz\.dll", re.I),                          ("verbs", ["quartz"])),
    (re.compile(r"mfplat|mfreadwrite|mferror|media foundation", re.I), ("verbs", ["mf"])),
    (re.compile(r"mfc42\.dll", re.I),                           ("verbs", ["mfc42"])),
    (re.compile(r"riched20\.dll", re.I),                        ("verbs", ["riched20"])),
    (re.compile(r"vkCreateInstance|no suitable vulkan|dxvk fail|failed to create.*vulkan|vulkan.*not.*supported", re.I), ("dxvk_off",)),
    (re.compile(r"unhandled page fault|page fault on (read|write)", re.I), ("wine_alt",)),
    (re.compile(r"esync.*fail|fsync.*fail|futex_waitv.*fail|fsync: .*error|esync: .*error", re.I), ("sync_off",)),
]

_retried = set()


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


def get_fixes(exe_path):
    """Сохранённые фиксы для exe (verbs/dxvk_off/wine_alt) или {}."""
    return _load_all().get(str(exe_path), {})


def plan_from_log(log_path):
    """План фиксов по тексту лога: {verbs:[...], dxvk_off, wine_alt}."""
    plan = {"verbs": [], "dxvk_off": False, "wine_alt": False, "sync_off": False}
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
            plan["dxvk_off"] = True
        elif action[0] == "wine_alt":
            plan["wine_alt"] = True
        elif action[0] == "sync_off":
            plan["sync_off"] = True
    return plan


def _has_fixes(plan):
    return bool(plan and (plan.get("verbs") or plan.get("dxvk_off")
                          or plan.get("wine_alt") or plan.get("sync_off")))


def apply_plan(exe_path, plan):
    """Сохраняет per-exe фиксы и применяет winetricks-verbs / Wine staging.

    dxvk_off/wine_alt запоминаются и применяются при запуске (launcher.launch).
    """
    if not _has_fixes(plan):
        return False
    key = str(exe_path)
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
    data[key] = cur
    _save_all(data)
    if plan.get("verbs"):
        try:
            from modules.winetricks import download_winetricks, install_via_winetricks
            if download_winetricks():
                fix(f"Автофикс DLL: {', '.join(plan['verbs'])}")
                install_via_winetricks(plan["verbs"], set(), exe_path=exe_path)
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
                if download_file(WINE_ALT_MIRRORS, WINE_ALT_BIN, "Wine Staging", min_size_mb=50):
                    try:
                        WINE_ALT_BIN.chmod(0o755)
                    except OSError as e:
                        debug.dbg_exc(e, "autofix/chmod")
                    ok("Wine Staging скачан")
                else:
                    warn("Wine Staging не скачан — фоллбэк недоступен")
        except Exception as e:
            debug.dbg_exc(e, "autofix/wine_alt")
    if plan.get("dxvk_off"):
        ok("DXVK будет отключён для этой игры (нет Vulkan)")
    if plan.get("sync_off"):
        ok("esync/fsync будут отключены для этой игры (сбой синхронизации)")
    return True


_maxfps_rolled = set()


def mark_maxfps_off(exe_path, reason):
    """Помечает игру: агрессивный maxfps ей больше не применяется."""
    key = str(exe_path)
    data = _load_all()
    cur = data.get(key, {})
    cur["maxfps_off"] = True
    cur["maxfps_off_reason"] = reason
    data[key] = cur
    _save_all(data)


def try_maxfps_rollback(exe_path, log_path, rc):
    """Игра с активным maxfps упала рано -> отключаем агрессивное ДЛЯ НЕЁ,
    сообщаем и один раз перезапускаем без него."""
    from modules import smooth
    if not smooth.maxfps_active():
        return False
    key = str(exe_path)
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


def try_autofix(exe_path, log_path):
    """Один автоперезапуск на exe за сессию: применяет план и перезапускает."""
    key = str(exe_path)
    if key in _retried:
        return False
    plan = plan_from_log(log_path)
    if not _has_fixes(plan):
        return False
    _retried.add(key)
    fix(f"Автофикс по логу: {Path(log_path).name}")
    apply_plan(exe_path, plan)
    try:
        from modules import launcher
        info("Перезапускаю игру с применёнными фиксами...")
        launcher.launch(Path(exe_path))
        return True
    except Exception as e:
        debug.dbg_exc(e, "autofix/relaunch")
        return False
