#!/usr/bin/env python3
# Двухуровневая справка: help / help all / категории / поиск + семейство fix.
import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_hl_")

from modules import help as hm  # noqa: E402
from modules import ui  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


def cap(fn, *a):
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(*a)
    return buf.getvalue()


print("== 1. help по умолчанию — короткий ==")
short = cap(ui.cmd_help, "")
check("есть maxfps", "maxfps" in short)
check("есть подсказка help all", "help all" in short)
n_short = len([l for l in short.splitlines() if " — " in l])
check("короткий: <= 14 строк команд", n_short <= 14)

print("== 2. help all — полный ==")
full = cap(ui.cmd_help, "all")
canon = {hm.canonical(k) for k in set(ui.COMMAND_REGISTRY) | set(ui.ARGS_COMMANDS) | set(ui.EXIT_COMMANDS)}
n_full = len([l for l in full.splitlines() if " — " in l])
check("полный: все канонические команды", n_full >= len(canon))
check("полный больше короткого", n_full > n_short)

print("== 3. категории ==")
fps = cap(ui.cmd_help, "fps")
check("fps: есть maxfps/smooth", "maxfps" in fps and "smooth" in fps)
check("fps: нет minecraft", "minecraft" not in fps)
mc = cap(ui.cmd_help, "minecraft")
check("minecraft: есть fo/optifine", "fo" in mc and "optifine" in mc)

print("== 4. поиск ==")
s1 = cap(ui.cmd_help, "шейдер")
check("поиск 'шейдер' -> shaders", "shaders" in s1)
s2 = cap(ui.cmd_help, "vkd3d")
check("поиск 'vkd3d' -> vkd3d", "vkd3d" in s2)
s3 = cap(ui.cmd_help, "несуществующее-слово-xyz")
check("поиск без результатов — подсказка", "не найдено" in s3.lower())

print("== 5. resolve_command ==")
h, a = ui.resolve_command("help all")
check("help all -> cmd_help, 'all'", h is ui.cmd_help and a == "all")
h2, a2 = ui.resolve_command("help")
check("help -> cmd_help, ''", h2 is ui.cmd_help and a2 == "")
h3, a3 = ui.resolve_command("fix verify")
check("fix verify -> cmd_fix", h3 is ui.cmd_fix and a3 == "verify")

print("== 6. семейство fix ==")
with mock.patch.object(ui, "cmd_verify", return_value=True) as mv:
    ui.cmd_fix("verify")
check("fix verify -> cmd_verify", mv.called)
with mock.patch("modules.wine.cmd_dxvk", return_value=True) as md:
    ui.cmd_fix("dxvk")
check("fix dxvk -> wine.cmd_dxvk", md.called)
with mock.patch("modules.wine.cmd_vkd3d", return_value=True) as mvk:
    ui.cmd_fix("vkd3d")
check("fix vkd3d -> wine.cmd_vkd3d", mvk.called)

print("== 7. fix в EXPECTED_COMMANDS и COMMAND_HELP ==")
from modules.config import EXPECTED_COMMANDS
check("fix в EXPECTED_COMMANDS", "fix" in EXPECTED_COMMANDS)
check("fix в COMMAND_HELP", "fix" in hm.COMMAND_HELP)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ДВУХУРОВНЕВОЙ СПРАВКИ ПРОЙДЕНЫ")
