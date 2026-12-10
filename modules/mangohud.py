"""MangoHud: ровные 60 FPS (конфиг) + portable-детект без root.

DXVK_HUD/MANGOHUD=1 только включает оверлей; без конфига нет лимита FPS.
Генерируем ~/.config/MangoHud/MangoHud.conf (fps_limit=60, vsync, frame_timing,
position, gpu/cpu stats). Portable-детект ищет бинарь/библиотеку в home;
если нет — честная админ-команда, запуск НЕ блокируется.
"""
import shutil
from pathlib import Path
from modules import debug, state
from modules.colors import ok, info, warn, hint
from modules.config import HOME, WINE_DIR

MANGOHUD_CONF_DIR = HOME / ".config" / "MangoHud"
MANGOHUD_CONF = MANGOHUD_CONF_DIR / "MangoHud.conf"

DEFAULT_CONF = (
    "# wine-installer: ровные 60 FPS + статистика\n"
    "fps_limit=60\n"
    "vsync=1\n"
    "frame_timing=1\n"
    "frametime=1\n"
    "position=top-left\n"
    "gpu_stats=1\n"
    "gpu_temp=1\n"
    "cpu_stats=1\n"
    "cpu_temp=1\n"
)


def ensure_config():
    """Генерирует MangoHud.conf идемпотентно. Возвращает путь."""
    try:
        MANGOHUD_CONF_DIR.mkdir(parents=True, exist_ok=True)
        if (not MANGOHUD_CONF.exists()
                or MANGOHUD_CONF.read_text(encoding="utf-8") != DEFAULT_CONF):
            MANGOHUD_CONF.write_text(DEFAULT_CONF, encoding="utf-8")
    except Exception as e:
        debug.dbg_exc(e, "mangohud/ensure_config")
    return MANGOHUD_CONF


def detect_mangohud():
    """MangoHud: системный бинарь или portable-библиотека в home. None если нет."""
    exe = shutil.which("mangohud")
    if exe:
        return exe
    bases = [
        HOME / ".local" / "lib",
        HOME / ".local" / "lib" / "mangohud",
        HOME / ".local" / "share" / "MangoHud",
        WINE_DIR / "mangohud",
        HOME / "MangoHud",
        Path("/usr/lib64/mangohud"),
        Path("/usr/lib/mangohud"),
    ]
    for base in bases:
        try:
            if not base.exists():
                continue
            for name in ("libMangoHud.so", "libMangoHud_dlsym.so", "mangohud"):
                p = base / name
                if p.exists():
                    return str(p)
            for p in base.rglob("libMangoHud*.so"):
                return str(p)
        except Exception as e:
            debug.dbg_exc(e, "mangohud/detect")
    return None


def admin_hint():
    return ("MangoHud не найден. Админ-команда: sudo dnf install mangohud "
            "(РЕД ОС/RHEL) — или положи portable libMangoHud.so в ~/MangoHud")


def cmd_hud(arg=""):
    """hud — MangoHud: hud on|off|config|status (ровные 60 FPS)."""
    from modules.settings import load_settings, save_settings, apply_settings
    arg = (arg or "").strip().lower()
    s = load_settings()
    if arg in ("on", "вкл", "1", "true"):
        s["use_mangohud"] = True
        save_settings(s)
        apply_settings()
        ensure_config()
        ok("MangoHud включён — fps_limit=60, vsync, статистика")
        if not detect_mangohud():
            hint(admin_hint())
    elif arg in ("off", "выкл", "0", "false"):
        s["use_mangohud"] = False
        save_settings(s)
        apply_settings()
        ok("MangoHud выключен")
    elif arg in ("config", "конфиг"):
        p = ensure_config()
        ok(f"Конфиг: {p}")
        info(DEFAULT_CONF)
    else:
        found = detect_mangohud()
        on = bool(s.get("use_mangohud"))
        info(f"MangoHud: {'вкл' if on else 'выкл'}; найден: {found or 'нет'}")
        if not found:
            hint(admin_hint())
        hint("hud on|off|config — управление; конфиг ~/.config/MangoHud/MangoHud.conf")
    return True
