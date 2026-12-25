#!/usr/bin/env python3
"""База знаний установщиков: новые VC++ verbs, botva2/isbass-hint без verbs,
preflight MFC42 (неудача winetricks -> inno_silent, ретрай до 3 попыток),
журнал решений автофикса."""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_kb_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import autofix, installer_preflight, prefix, winetricks, launcher  # noqa: E402
from modules.config import LOG_DIR  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="wi_kb_roots_"))


def plan_for(text):
    p = tmp / "crash.log"
    p.write_text(text, encoding="utf-8")
    return autofix.plan_from_log(p)


print("== 1. новые VC++ verbs ==")
check("msvcp140.dll -> vcrun2015",
      "vcrun2015" in plan_for("err:module:import_dll Library msvcp140.dll not found")["verbs"])
check("vcruntime140.dll -> vcrun2015",
      "vcrun2015" in plan_for("err:module:import_dll Library vcruntime140.dll not found")["verbs"])
pl = plan_for("err:module:import_dll Library msvcr100.dll not found")
check("msvcr100.dll -> vcrun2010", "vcrun2010" in pl["verbs"])
check("msvcr100 без дублей", pl["verbs"].count("vcrun2010") == 1)
check("msvcr90.dll -> vcrun2008",
      "vcrun2008" in plan_for("err:module:import_dll Library msvcr90.dll not found")["verbs"])

print("== 2. botva2/isbass -> hint БЕЗ verbs (недоказано) ==")
pl = plan_for('err:module:import_dll Library botva2.dll (which is needed by L"C:\\setup.tmp\\skin.dll") not found')
check("botva2: hint есть", bool(pl["hints"]))
check("botva2: /VERYSILENT в hint", any("/VERYSILENT" in h for h in pl["hints"]))
check("botva2: innoextract в hint", any("innoextract" in h for h in pl["hints"]))
check("botva2: verbs НЕ добавлены", pl["verbs"] == [])
pl = plan_for("Runtime Error (at -1:0): Cannot Import dll:<utf8>C:\\users\\stud\\Temp\\isbass.dll.")
check("isbass: hint без verbs", bool(pl["hints"]) and pl["verbs"] == [])

print("== 3. здоровый лог ==")
pl = plan_for("wine: ok\nframe 1\nframe 2\n")
check("healthy: verbs пусты", pl["verbs"] == [])
check("healthy: hints пусты", pl["hints"] == [])

print("== 4. preflight: неудача winetricks -> inno_silent, ретрай до 3 попыток ==")
exe = tmp / "setup_game.exe"
exe.write_bytes(b"MZ")
with mock.patch.object(autofix, "_mfc42_installed", return_value=False), \
     mock.patch.object(winetricks, "download_winetricks", return_value=True), \
     mock.patch.object(winetricks, "install_via_winetricks", return_value=False) as iw:
    r = installer_preflight.maybe_preflight(exe)
check("preflight отработал", r is True)
check("winetricks mfc42 пробовали", iw.called and iw.call_args.args[0] == ["mfc42"])
check("неудача -> inno_silent", autofix.get_fixes(exe).get("inno_silent") is True)
check("флаг mfc42_preflight", autofix.get_fixes(exe).get("mfc42_preflight") is True)
with mock.patch.object(autofix, "_mfc42_installed", return_value=False), \
     mock.patch.object(winetricks, "download_winetricks", return_value=True), \
     mock.patch.object(winetricks, "install_via_winetricks", return_value=False) as iw2:
    r2 = installer_preflight.maybe_preflight(exe)
check("второй запуск ретраит winetricks (средовой сбой не навсегда)", r2 is True and iw2.called)
with mock.patch.object(autofix, "_mfc42_installed", return_value=False), \
     mock.patch.object(winetricks, "download_winetricks", return_value=True), \
     mock.patch.object(winetricks, "install_via_winetricks", return_value=False) as iw3:
    r3 = installer_preflight.maybe_preflight(exe)
check("третья попытка тоже ретраит", r3 is True and iw3.called)
with mock.patch.object(winetricks, "download_winetricks") as dw4, \
     mock.patch.object(winetricks, "install_via_winetricks") as iw4:
    r4 = installer_preflight.maybe_preflight(exe)
check("после 3 попыток winetricks больше не дёргаем", r4 is False and not dw4.called and not iw4.called)
game = tmp / "game.exe"
game.write_bytes(b"MZ")
check("обычная игра не трогается", installer_preflight.maybe_preflight(game) is False)
check("у игры нет флагов", not autofix.get_fixes(game))
exe2 = tmp / "installer2.exe"
exe2.write_bytes(b"MZ")
with mock.patch.object(autofix, "_mfc42_installed", return_value=True), \
     mock.patch.object(winetricks, "download_winetricks") as dw3:
    r3 = installer_preflight.maybe_preflight(exe2)
check("MFC42 уже есть -> выход без winetricks", r3 is False and not dw3.called)
check("без inno_silent когда MFC42 есть", not autofix.get_fixes(exe2).get("inno_silent"))
src = (ROOT / "modules" / "launcher.py").read_text(encoding="utf-8")
check("launch() зовёт maybe_preflight", "maybe_preflight(path)" in src)

print("== 5. журнал решений автофикса ==")
exe3 = tmp / "setup_kb.exe"
exe3.write_bytes(b"MZ")
logf = tmp / "kb.log"
logf.write_text("err:module:import_dll Library msvcr90.dll not found\n", encoding="utf-8")
with mock.patch.object(launcher, "launch"), \
     mock.patch.object(winetricks, "download_winetricks", return_value=False), \
     mock.patch.object(prefix, "get_prefix_path", return_value=str(tmp / "nopref")):
    autofix.try_autofix(exe3, logf)
dec = LOG_DIR / "autofix_decisions.log"
check("журнал создан", dec.is_file())
body = dec.read_text(encoding="utf-8")
check("журнал: exe и verb", "setup_kb.exe" in body and "vcrun2008" in body)
check("журнал: поле inno_silent", "inno_silent=" in body)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ INSTALLER_KB ПРОЙДЕНЫ")
