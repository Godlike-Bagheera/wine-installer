"""Глобальные флаги, изменяемые в рантайме.

Пользовательские опции (dxvk_hud / mangohud / gamescope / per-game prefix /
log_keep_days) живут здесь: их загружает settings.apply_settings() из
settings.json, а потребители (prefix.py, launcher.py, debug.py) читают
state.* — а не константы config.py, которые фиксированы на этапе импорта.
Константы USE_* в config.py остались только как значения по умолчанию.
"""
import os
import sys

DEBUG_MODE = ("--debug" in sys.argv) or (os.environ.get("WI_DEBUG") == "1")
QUIET_MODE = False

# Runtime-носители пользовательских настроек (см. DEFAULT_SETTINGS в config.py)
USE_DXVK_HUD = False
USE_DXVK_GPLASYNC = False
USE_MANGOHUD = False
USE_GAMESCOPE = False
USE_GAMESCOPE_FSR = False
# Активный профиль максимума FPS: "" / "maxfps" / "fsr" (settings.maxfps_mode).
# Потребители: smooth.smooth_env (WINEDEBUG/vsync-off), gamescope (tearing).
MAXFPS_MODE = ""
USE_TTS_NOTIFY = False
USE_PER_GAME_PREFIX = False
LOG_KEEP_DAYS = 30

# Автопочинка игр по логу и префетч ассетов Mojang (см. settings.apply_settings)
AUTOFIX_GAMES = True
MC_PREFETCH_ASSETS = True
MC_PREFETCH_LIBS = True

# Счётчики для slow-mode в download.py
slow_mirror_count = 0
slow_mode_active = False


def atomic_write_text(path, text):
    """Атомарная запись текста: tmp-файл рядом + os.replace.

    Защита settings/history/gamefixes/mirror-cache от повреждения при
    выключении питания посреди записи: файл либо старый, либо новый."""
    import threading
    from pathlib import Path
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    # pid+tid: параллельные потоки (префетч, фоновые игры) не сталкиваются
    # на одном tmp-имени; fsync — содержимое долетает до диска до rename.
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
