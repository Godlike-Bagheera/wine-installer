#!/usr/bin/env python3
"""Автофиксы репаков v2: ретрай MFC42-preflight, снятие /VERYSILENT при живом
MFC42, детект Inno по телу exe, тихий фолбек botva2/isbass и пустого лога.

Self-contained: fake HOME, моки winetricks/launch. Реальной сети нет."""
import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_rpa_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import autofix, installer_preflight, launcher, state, winetricks  # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="wi_rpa_roots_"))
INNO_MARK = b"MZ" + b"\x00" * 64 + b"Inno Setup Setup Data (6.2.0)" + b"\x00" * 64

print("== 1. is_inno_setup: маркер в теле exe, не имя ==")
inno_exe = tmp / "setup.exe"
inno_exe.write_bytes(INNO_MARK)
check("ANSI-маркер -> True", autofix.is_inno_setup(inno_exe) is True)
u16 = tmp / "installer_u16.exe"
u16.write_bytes(b"MZ" + "Inno Setup".encode("utf-16-le"))
check("UTF-16 маркер -> True", autofix.is_inno_setup(u16) is True)
nsis = tmp / "setup_nsis.exe"
nsis.write_bytes(b"MZ" + b"Nullsoft Install System")
check("NSIS -> False", autofix.is_inno_setup(nsis) is False)
check("несуществующий -> False", autofix.is_inno_setup(tmp / "nope.exe") is False)

print("== 2. preflight: ретрай после средовой неудачи, снятие inno_silent при успехе ==")
exe = tmp / "setup_retry.exe"
exe.write_bytes(b"MZ")
installed = [False]
with mock.patch.object(autofix, "_mfc42_installed", side_effect=lambda p: installed[0]), \
     mock.patch.object(winetricks, "download_winetricks", return_value=True), \
     mock.patch.object(winetricks, "install_via_winetricks", return_value=False) as iw, \
     redirect_stdout(io.StringIO()):
    r1 = installer_preflight.maybe_preflight(exe)
check("первая неудача -> inno_silent", r1 is True and autofix.get_fixes(exe).get("inno_silent") is True)
with mock.patch.object(autofix, "_mfc42_installed", side_effect=lambda p: installed[0]), \
     mock.patch.object(winetricks, "download_winetricks", return_value=True), \
     mock.patch.object(winetricks, "install_via_winetricks", return_value=False) as iw2, \
     redirect_stdout(io.StringIO()):
    r2 = installer_preflight.maybe_preflight(exe)
check("следующий запуск ретраит (не навсегда)", r2 is True and iw2.called)
installed[0] = True
with mock.patch.object(autofix, "_mfc42_installed", side_effect=lambda p: installed[0]), \
     redirect_stdout(io.StringIO()):
    r3 = installer_preflight.maybe_preflight(exe)
check("MFC42 появился -> preflight молчит", r3 is False)
check("inno_silent снят — мастер снова обычный", not autofix.get_fixes(exe).get("inno_silent"))
exe_cap = tmp / "setup_cap.exe"
exe_cap.write_bytes(b"MZ")
with mock.patch.object(autofix, "_mfc42_installed", return_value=False), \
     mock.patch.object(winetricks, "download_winetricks", return_value=True), \
     mock.patch.object(winetricks, "install_via_winetricks", return_value=False), \
     redirect_stdout(io.StringIO()):
    for _ in range(3):
        installer_preflight.maybe_preflight(exe_cap)
with mock.patch.object(winetricks, "download_winetricks") as dw, \
     mock.patch.object(winetricks, "install_via_winetricks") as iwcap, \
     redirect_stdout(io.StringIO()):
    r4 = installer_preflight.maybe_preflight(exe_cap)
check("кап 3 попытки: дальше без winetricks", r4 is False and not dw.called and not iwcap.called)

print("== 3. _build_cmd: /VERYSILENT снимается когда MFC42 доставлен ==")
state.USE_GAMESCOPE = False
marked = tmp / "setup_marked.exe"
marked.write_bytes(b"MZ")
autofix.set_fix(marked, "inno_silent", True)
with mock.patch.object(autofix, "_mfc42_installed", return_value=False):
    cmd = launcher._build_cmd(marked, use_gm=False)
check("MFC42 нет -> тихие аргументы", "/VERYSILENT" in cmd)
with mock.patch.object(autofix, "_mfc42_installed", return_value=True):
    cmd2 = launcher._build_cmd(marked, use_gm=False)
check("MFC42 есть -> обычный мастер", "/VERYSILENT" not in cmd2)
check("пометка inno_silent снята", not autofix.get_fixes(marked).get("inno_silent"))

print("== 4. botva2/isbass -> тихий фолбек как у ISSkin ==")
for tag, line in (("botva2", 'err:module:import_dll Library botva2.dll (which is needed by '
                             'L"C:\\setup.tmp\\skin.dll") not found'),
                  ("isbass", 'Runtime Error (at -1:0): Cannot Import dll:<utf8>C:\\Temp\\isbass.dll.')):
    ex = tmp / f"setup_{tag}.exe"
    ex.write_bytes(b"MZ")
    lg = tmp / f"{tag}.log"
    lg.write_text(line, encoding="utf-8")
    with mock.patch.object(autofix, "_mfc42_installed", return_value=False), \
         redirect_stdout(io.StringIO()):
        r = autofix._maybe_inno_silent(ex, lg)
    check(f"{tag}: пометка inno_silent", r is True and autofix.get_fixes(ex).get("inno_silent") is True)
healthy = tmp / "healthy.log"
healthy.write_text("wine: ok\nframe 1\n", encoding="utf-8")
ex_h = tmp / "setup_healthy.exe"
ex_h.write_bytes(b"MZ")
check("здоровый лог -> без пометки", autofix._maybe_inno_silent(ex_h, healthy) is False)

print("== 5. Inno + пустой лог -> один тихий перезапуск ==")
empty = tmp / "empty.log"
empty.write_text("", encoding="utf-8")
ex_e = tmp / "setup_empty.exe"
ex_e.write_bytes(INNO_MARK)
with mock.patch.object(launcher, "launch") as la, redirect_stdout(io.StringIO()):
    r = autofix.maybe_inno_empty_log_fallback(ex_e, empty)
check("пустой лог -> тихий перезапуск", r is True and la.called)
check("пометка inno_silent стоит", autofix.get_fixes(ex_e).get("inno_silent") is True)
with mock.patch.object(launcher, "launch") as la2, redirect_stdout(io.StringIO()):
    r2 = autofix.maybe_inno_empty_log_fallback(ex_e, empty)
check("повторного перезапуска нет (пометка ограничивает)", r2 is False and not la2.called)
ex_n = tmp / "setup_noise.exe"
ex_n.write_bytes(INNO_MARK)
noise = tmp / "noise.log"
noise.write_text("max system bytes = 123\nin use bytes = 45\n", encoding="utf-8")
with mock.patch.object(launcher, "launch") as la3, redirect_stdout(io.StringIO()):
    r3 = autofix.maybe_inno_empty_log_fallback(ex_n, noise)
check("шумовой лог без осмысленных строк -> тоже фолбек", r3 is True and la3.called)
ex_m = tmp / "setup_meaningful.exe"
ex_m.write_bytes(INNO_MARK)
mean = tmp / "mean.log"
mean.write_text("err:module:import_dll Library MFC42.DLL not found\n", encoding="utf-8")
with mock.patch.object(launcher, "launch") as la4, redirect_stdout(io.StringIO()):
    r4 = autofix.maybe_inno_empty_log_fallback(ex_m, mean)
check("осмысленный лог -> фолбек НЕ вмешивается (разбор по логу)", r4 is False and not la4.called)
ex_ns = tmp / "setup_notinno.exe"
ex_ns.write_bytes(b"MZ" + b"Nullsoft")
with mock.patch.object(launcher, "launch") as la5, redirect_stdout(io.StringIO()):
    r5 = autofix.maybe_inno_empty_log_fallback(ex_ns, empty)
check("не-Inno установщик -> без тихих Inno-аргументов", r5 is False and not la5.called)
src = (ROOT / "modules" / "launcher.py").read_text(encoding="utf-8")
check("_finalize_game зовёт maybe_inno_empty_log_fallback",
      "maybe_inno_empty_log_fallback(path, log_path)" in src)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ АВТОФИКСОВ РЕПАКОВ V2 ПРОЙДЕНЫ")
