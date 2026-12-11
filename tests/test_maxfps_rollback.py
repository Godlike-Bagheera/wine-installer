#!/usr/bin/env python3
'''maxfps: per-game откат при раннем падении, агрессивное только по кнопке.'''
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_mf_")

from modules import smooth, state, autofix, launcher, gamescope  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="mf_"))
exe = tmp / "g.exe"
exe.write_bytes(b"MZ")

print("== 1. vsync-off только при allow_maxfps ==")
with mock.patch.object(state, "MAXFPS_MODE", "maxfps", create=True):
    check("inline True: vsync-off", "syncInterval = 0" in smooth.dxvk_conf_inline(True))
    check("inline False: без vsync-off", "syncInterval" not in smooth.dxvk_conf_inline(False))
    check("text False: без vsync-off", "syncInterval" not in smooth.dxvk_conf_text(False))
with mock.patch.object(state, "MAXFPS_MODE", "", create=True):
    check("maxfps выкл: без vsync-off", "syncInterval" not in smooth.dxvk_conf_inline(True))

print("== 2. пометка игры ==")
autofix.mark_maxfps_off(exe, "тест")
fx = autofix.get_fixes(exe)
check("maxfps_off сохранён", fx.get("maxfps_off") is True and fx.get("maxfps_off_reason") == "тест")

print("== 3. откат: один перезапуск, потом блок ==")
exe2 = tmp / "g2.exe"
exe2.write_bytes(b"MZ")
with mock.patch.object(smooth, "maxfps_active", return_value=True), \
     mock.patch.object(launcher, "launch") as la:
    r1 = autofix.try_maxfps_rollback(exe2, tmp / "l.log", 1)
    r2 = autofix.try_maxfps_rollback(exe2, tmp / "l.log", 1)
check("первый перезапускает", r1 is True and la.call_count == 1)
check("повтор не перезапускает", r2 is False)
check("игра помечена", autofix.get_fixes(exe2).get("maxfps_off") is True)

print("== 4. maxfps выкл -> no-op ==")
exe3 = tmp / "g3.exe"
exe3.write_bytes(b"MZ")
with mock.patch.object(smooth, "maxfps_active", return_value=False), \
     mock.patch.object(launcher, "launch") as la:
    r = autofix.try_maxfps_rollback(exe3, tmp / "l.log", 1)
check("no-op", r is False and not la.called)

print("== 5. tearing только при allow_maxfps ==")
with mock.patch.object(state, "USE_GAMESCOPE", True, create=True), \
     mock.patch.object(state, "MAXFPS_MODE", "maxfps", create=True), \
     mock.patch.object(gamescope, "find_gamescope", return_value="/x/gamescope"), \
     mock.patch.object(gamescope, "supports_flag", return_value=True), \
     mock.patch.object(gamescope, "build_wrapper",
                       side_effect=lambda base, fsr=False, tearing=False: ["--tear" if tearing else "--note"] + base):
    cmd_on = launcher._build_cmd(exe, False, allow_maxfps=True)
    cmd_off = launcher._build_cmd(exe, False, allow_maxfps=False)
check("tearing при True", cmd_on[1] == "--tear")
check("без tearing при False", cmd_off[1] == "--note")

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ MAXFPS-ОТКАТА ПРОЙДЕНЫ")
