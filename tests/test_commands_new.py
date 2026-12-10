#!/usr/bin/env python3
"""Этап 9 (финал): регистрация новых команд + переключателей настроек."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_cmd_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import help as H                      # noqa: E402
from modules.ui import COMMAND_REGISTRY, ARGS_COMMANDS, EXIT_COMMANDS  # noqa: E402
from modules.config import EXPECTED_COMMANDS, DEFAULT_SETTINGS  # noqa: E402
from modules.commands_extra import cmd_settings    # noqa: E402
from modules.settings import load_settings         # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


print("== 1. Новые команды зарегистрированы всюду ==")
allk = set(COMMAND_REGISTRY) | set(ARGS_COMMANDS) | set(EXIT_COMMANDS)
for cmd in ("vkd3d", "hud"):
    check(f"{cmd} в EXPECTED_COMMANDS", cmd in EXPECTED_COMMANDS)
    check(f"{cmd} в реестре", cmd in allk)
    check(f"{cmd} в COMMAND_HELP", cmd in H.COMMAND_HELP)
    check(f"{cmd} описание <=90 одной строкой",
          "\n" not in H.COMMAND_HELP[cmd] and len(H.COMMAND_HELP[cmd]) <= 90)
check("алиас d3d12 -> vkd3d", H.ALIASES.get("d3d12") == "vkd3d" and "d3d12" in allk)
check("алиас mangohud -> hud", H.ALIASES.get("mangohud") == "hud" and "mangohud" in allk)
canon = {H.canonical(k) for k in allk}
check("canon == EXPECTED_COMMANDS", canon == set(EXPECTED_COMMANDS))
check("COMMAND_HELP == canon", set(H.COMMAND_HELP) == canon)

print("== 2. Новые переключатели настроек ==")
check("use_dxvk_gplasync в DEFAULT_SETTINGS", "use_dxvk_gplasync" in DEFAULT_SETTINGS)
check("use_gamescope_fsr в DEFAULT_SETTINGS", "use_gamescope_fsr" in DEFAULT_SETTINGS)
cmd_settings("fsr on")
check("settings fsr on -> use_gamescope_fsr=True", load_settings().get("use_gamescope_fsr") is True)
cmd_settings("fsr off")
check("settings fsr off -> False", load_settings().get("use_gamescope_fsr") is False)
cmd_settings("gplasync on")
check("settings gplasync on -> use_dxvk_gplasync=True", load_settings().get("use_dxvk_gplasync") is True)
cmd_settings("gplasync off")
check("settings gplasync off -> False", load_settings().get("use_dxvk_gplasync") is False)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ НОВЫХ КОМАНД/НАСТРОЕК ПРОЙДЕНЫ")
