#!/usr/bin/env python3
"""autofix: ключ per-game фиксов совпадает с ключом префикса (resolve).

Баг: префикс игры ключуется по resolve() пути (prefix.get_prefix_path), а
фиксы (dxvk_off/maxfps_off/gamescope_off/steam_appid/...) — по сырому str().
Игра, запущенная через симлинк ~/games и по реальному пути с D, получала
РАЗНЫЕ ключи: пометка «gamescope_off/maxfps_off» не действовала при другом
представлении пути, игра снова падала. Фикс: единый ключ _key()=resolve().
RED->GREEN.
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_afk_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import autofix, prefix, state  # noqa: E402

fails = []


def check(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="afk_"))
real = tmp / "real"
real.mkdir()
exe = real / "game.exe"
exe.write_bytes(b"MZ")
linkdir = tmp / "link"
linkdir.symlink_to(real, target_is_directory=True)
link_exe = linkdir / "game.exe"

state.USE_PER_GAME_PREFIX = True
check("префикс: ключ по симлинку == по реальному пути (эталон)",
      prefix.get_prefix_path(link_exe) == prefix.get_prefix_path(exe))

autofix.mark_gamescope_off(link_exe, "раннее падение")
check("gamescope_off виден по реальному пути",
      autofix.get_fixes(exe).get("gamescope_off") is True)
autofix.mark_maxfps_off(exe, "раннее падение")
check("maxfps_off виден по симлинку",
      autofix.get_fixes(link_exe).get("maxfps_off") is True)
autofix.set_fix(link_exe, "steam_appid", "123")
check("steam_appid виден по реальному пути",
      autofix.get_fixes(exe).get("steam_appid") == "123")

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ КЛЮЧЕЙ AUTOFIX ПРОЙДЕНЫ")
