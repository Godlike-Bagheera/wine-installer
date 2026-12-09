"""Проверки универсальной плавности (modules/smooth.py)."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("WI_FAKE_HOME", "1")

from modules import smooth  # noqa: E402


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    assert cond, name


tmp = Path(tempfile.mkdtemp())
s32 = tmp / "drive_c" / "windows" / "system32"
s32.mkdir(parents=True)
(s32 / "d3d11.dll").write_bytes(b"DXVK" + b"x" * 300000)
(s32 / "dxgi.dll").write_bytes(b"DXVK" + b"x" * 300000)
check("DXVK распознан в префиксе", smooth.dxvk_active(tmp))
(s32 / "d3d11.dll").write_bytes(b"MZ" + b"x" * 300000)
check("чужая DLL не считается DXVK", not smooth.dxvk_active(tmp))
check("kernel_fsync возвращает bool", isinstance(smooth.kernel_fsync(), bool))
check("лимит файлов поднят", smooth.raise_fd_limit() > 0)

def _fake_env(use_dxvk=True, exe_path=None):
    return {"WINEPREFIX": str(tmp)}


def _nvidia():
    return [("nvidia", "GTX 1660")]


def _amd():
    return [("amdgpu", "Radeon")]


smooth.get_wine_env = _fake_env
smooth.detect_gpus = _nvidia
env = smooth.smooth_env()
check("esync включён для всех игр", env.get("WINEESYNC") == "1")
check("NVIDIA-треддинг", env.get("__GL_THREADED_OPTIMIZATIONS") == "1")
check("постоянный кэш шейдеров DXVK", "wine-smooth" in env.get("DXVK_STATE_CACHE_PATH", ""))
check("WINEDEBUG заглушен", env.get("WINEDEBUG") == "-all")
smooth.detect_gpus = _amd
env2 = smooth.smooth_env()
check("Mesa-треддинг для AMD", env2.get("mesa_glthread") == "true")
check("NVIDIA-твики не лезут на AMD", "__GL_THREADED_OPTIMIZATIONS" not in env2)

calls = []
def _mate():
    return "mate"


def _fake_run(cmd, timeout=8):
    calls.append(cmd)
    return 0, ""


smooth.detect_compositor = _mate
smooth._run = _fake_run
smooth.pre_launch()
check("композитор погашен", any("false" in c for c in calls[-1]))
smooth.post_launch()
check("композитор возвращён", any("true" in c for c in calls[-1]))
check("счётчик игр обнулён", smooth._comp_state["depth"] == 0)

from modules.ui import COMMAND_REGISTRY, ARGS_COMMANDS  # noqa: E402
check("команда smooth зарегистрирована", "smooth" in ARGS_COMMANDS)
check("команда game-doctor зарегистрирована", "game-doctor" in COMMAND_REGISTRY)

print("\nВСЕ ПРОВЕРКИ SMOOTH ПРОЙДЕНЫ")
