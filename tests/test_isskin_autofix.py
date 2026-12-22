#!/usr/bin/env python3
"""Репаки Inno Setup + ISSkin (Хатаб и др.): Cannot Import dll isskin.dll.

Причина — нет нативного MFC42.DLL. План обязан ловить и строку Wine
import_dll, и сам диалог Inno; если MFC42 доставить не удалось (нет
cabextract/сети), exe помечается на тихую установку /VERYSILENT (мастер со
скином не создаётся). Игры без пометки тихие аргументы НЕ получают."""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_isskin_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import autofix, launcher, state  # noqa: E402
from modules import prefix  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="wi_isskin_roots_"))
WINE_LINE = ('err:module:import_dll Library MFC42.DLL (which is needed by '
             'L"C:\\users\\stud\\AppData\\Local\\Temp\\is-VGC6E.tmp\\isskin.dll") not found')
DIALOG = ('Runtime Error (at -1:0): Cannot Import dll:<utf8>'
          'C:\\users\\stud\\AppData\\Local\\Temp\\is-VGC6E.tmp\\isskin.dll.')


def log(text, name):
    p = tmp / name
    p.write_text(text, encoding="utf-8")
    return p


print("== 1. лог Wine import_dll -> mfc42 + подсказки тихой установки ==")
pl = autofix.plan_from_log(log(WINE_LINE, "wine.log"))
check("verbs содержит mfc42", "mfc42" in pl["verbs"])
check("подсказка /VERYSILENT", any("/VERYSILENT" in h for h in pl["hints"]))
check("подсказка innoextract", any("innoextract" in h for h in pl["hints"]))

print("== 2. только диалог Inno (без строки Wine) -> тоже mfc42 ==")
pl2 = autofix.plan_from_log(log(DIALOG, "dialog.log"))
check("dialog-only: verbs mfc42", "mfc42" in pl2["verbs"])

print("== 3. здоровый лог не трогается ==")
pl3 = autofix.plan_from_log(log("wine: ok\nframe 1\nframe 2\n", "healthy.log"))
check("healthy: без verbs", pl3["verbs"] == [])
check("healthy: без hints", pl3["hints"] == [])
check("healthy: не isskin-краш", not autofix.inno_isskin_crash("wine: ok\n"))

print("== 4. MFC42 не доставлен -> пометка inno_silent для этого exe ==")
exe = tmp / "setup.exe"
exe.write_bytes(b"MZ")
pref = tmp / "pref"
(pref / "drive_c" / "windows" / "syswow64").mkdir(parents=True)
with mock.patch.object(prefix, "get_prefix_path", return_value=str(pref)):
    r = autofix._maybe_inno_silent(exe, log(WINE_LINE, "wine2.log"))
check("_maybe_inno_silent True", r is True)
check("gamefixes: inno_silent", autofix.get_fixes(exe).get("inno_silent") is True)

print("== 5. MFC42 на месте -> тихая установка НЕ нужна ==")
exe2 = tmp / "setup2.exe"
exe2.write_bytes(b"MZ")
(pref / "drive_c" / "windows" / "syswow64" / "mfc42.dll").write_bytes(b"MZ")
with mock.patch.object(prefix, "get_prefix_path", return_value=str(pref)):
    r2 = autofix._maybe_inno_silent(exe2, log(WINE_LINE, "wine3.log"))
check("mfc42 есть -> False", r2 is False)
check("без пометки", not autofix.get_fixes(exe2).get("inno_silent"))

print("== 6. _build_cmd: тихие аргументы только помеченному exe ==")
state.USE_GAMESCOPE = False
cmd = launcher._build_cmd(exe, use_gm=False)
check("помеченный setup.exe -> /VERYSILENT", "/VERYSILENT" in cmd)
check("и /SUPPRESSMSGBOXES", "/SUPPRESSMSGBOXES" in cmd)
game = tmp / "game.exe"
game.write_bytes(b"MZ")
cmd2 = launcher._build_cmd(game, use_gm=False)
check("игра без пометки -> без тихих аргументов", "/VERYSILENT" not in cmd2)

print("== 7. try_autofix: winetricks не смог -> пометка и перезапуск ==")
exe3 = tmp / "setup3.exe"
exe3.write_bytes(b"MZ")
pref3 = tmp / "pref3"
(pref3 / "drive_c" / "windows" / "syswow64").mkdir(parents=True)
with mock.patch.object(prefix, "get_prefix_path", return_value=str(pref3)), \
     mock.patch("modules.winetricks.install_via_winetricks", return_value=False), \
     mock.patch("modules.winetricks.download_winetricks", return_value=True), \
     mock.patch.object(launcher, "launch") as la:
    r3 = autofix.try_autofix(exe3, log(WINE_LINE, "wine4.log"))
check("try_autofix перезапустил", r3 is True and la.called)
check("после неудачи winetricks: inno_silent", autofix.get_fixes(exe3).get("inno_silent") is True)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ISSKIN ПРОЙДЕНЫ")
