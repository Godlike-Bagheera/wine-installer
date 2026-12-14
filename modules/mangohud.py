"""MangoHud: ровные 60 FPS (конфиг) + portable-детект без root.

DXVK_HUD/MANGOHUD=1 только включает оверлей; без конфига нет лимита FPS.
Генерируем ~/.config/MangoHud/MangoHud.conf (fps_limit=60, vsync, frame_timing,
position, gpu/cpu stats). Portable-детект ищет бинарь/библиотеку в home;
если нет — честная админ-команда, запуск НЕ блокируется.
"""
import shutil
from pathlib import Path
from modules import debug
from modules.colors import ok, info, hint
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
    if arg.startswith("dxvk"):
        sub = arg[4:].strip()
        if sub in ("on", "вкл", "1", "true"):
            s["use_dxvk_hud"] = True
            save_settings(s)
            apply_settings()
            ok("DXVK-счётчик FPS включён (DXVK_HUD=fps, без root)")
        elif sub in ("off", "выкл", "0", "false"):
            s["use_dxvk_hud"] = False
            save_settings(s)
            apply_settings()
            ok("DXVK-счётчик FPS выключен")
        else:
            info(f"DXVK-счётчик FPS: {'вкл' if s.get('use_dxvk_hud') else 'выкл'} (DXVK_HUD=fps)")
            hint("hud dxvk on|off — счётчик FPS в углу (без root, не режет FPS)")
        return True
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
        mh_on = bool(s.get("use_mangohud"))
        dxvk_on = bool(s.get("use_dxvk_hud"))
        info(f"DXVK-счётчик FPS: {'вкл' if dxvk_on else 'выкл'} (DXVK_HUD=fps, без root)")
        info(f"MangoHud: {'вкл' if mh_on else 'выкл'}; найден: {found or 'нет'}")
        if mh_on and not found:
            from modules.colors import warn
            warn("MangoHud включён, но не найден — оверлей не появится")
            hint(admin_hint())
            hint("Без root: hud dxvk on — счётчик FPS средствами DXVK")
        elif not found:
            hint(admin_hint())
        hint("hud dxvk on|off|status — счётчик FPS; hud on|off|config — MangoHud")
    return True


def overlay_env(found):
    """Env для portable libMangoHud.so: OpenGL через LD_PRELOAD (dlsym-вариант
    предпочтительнее), Vulkan через явный слой (MangoHud.json рядом). Бинарь
    mangohud сам всё делает (препендится в _build_cmd) — для него env не нужен."""
    from pathlib import Path
    env = {}
    if not found:
        return env
    p = Path(found)
    if p.name == "mangohud":
        return env
    if p.suffix == ".so" or "libMangoHud" in p.name:
        dlsym = p.with_name("libMangoHud_dlsym.so")
        env["LD_PRELOAD"] = str(dlsym if dlsym.exists() else p)
        env["LD_LIBRARY_PATH"] = str(p.parent)
        if p.with_name("MangoHud.json").exists():
            env["VK_LAYER_PATH"] = str(p.parent)
            env["VK_INSTANCE_LAYERS"] = "VK_LAYER_MANGOHUD_overlay"
    return env
