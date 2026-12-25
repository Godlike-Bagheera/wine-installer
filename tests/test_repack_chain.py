#!/usr/bin/env python3
"""Цепочка автофикса репаков: botva2/isbass-лог без verbs больше не тупик
(тихий перезапуск один раз), ранний выход зовёт фолбек пустого лога,
VC++ 14.x не ставится дважды (vcrun2019 покрывает 2015/2017),
RULES покрывают msvcp110/msvcr110 (2012) и msvcp80/msvcr80 (2005).

Self-contained: fake HOME, моки launch/winetricks. Реальной сети нет."""
import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_rpc_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import autofix, launcher, winetricks  # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="wi_rpc_roots_"))


def plan_for(text):
    p = tmp / "crash.log"
    p.write_text(text, encoding="utf-8")
    return autofix.plan_from_log(p)


print("== 1. RULES: VC++ 2012/2005 (есть в DLL_FIXES, не было в RULES) ==")
for dll, verb in [("msvcp110.dll", "vcrun2012"), ("msvcr110.dll", "vcrun2012"),
                  ("msvcp80.dll", "vcrun2005"), ("msvcr80.dll", "vcrun2005")]:
    pl = plan_for(f"err:module:import_dll Library {dll} not found")
    check(f"{dll} -> {verb}", verb in pl["verbs"])
pl = plan_for("err:module:import_dll Library msvcr100.dll not found")
check("msvcr100 по-прежнему vcrun2010 (без дублей)",
      pl["verbs"].count("vcrun2010") == 1 and "vcrun2012" not in pl["verbs"])

print("== 2. VC++ 14.x: vcrun2019 не ставится вместе с vcrun2015 ==")
pl = plan_for("err:module:import_dll Library msvcp140.dll not found")
check("план содержит оба (KB не ломается)",
      "vcrun2019" in pl["verbs"] and "vcrun2015" in pl["verbs"])
exe_vc = tmp / "game_vc.exe"
exe_vc.write_bytes(b"MZ")
with mock.patch.object(winetricks, "download_winetricks", return_value=True), \
     mock.patch.object(winetricks, "install_via_winetricks", return_value=True) as iw, \
     redirect_stdout(io.StringIO()):
    autofix.apply_plan(exe_vc, pl)
installed = iw.call_args.args[0]
check("winetricks получил vcrun2019", "vcrun2019" in installed)
check("vcrun2015 НЕ ставится после vcrun2019", "vcrun2015" not in installed)
check("без vcrun2019 старый verb остаётся",
      autofix._install_verbs(["vcrun2015", "mfc42"]) == ["vcrun2015", "mfc42"])

print("== 3. botva2-лог без verbs: тихий перезапуск ОДИН раз ==")
exe_b = tmp / "setup_botva.exe"
exe_b.write_bytes(b"MZ")
log_b = tmp / "botva.log"
log_b.write_text('err:module:import_dll Library botva2.dll (which is needed by '
                 'L"C:\\setup.tmp\\skin.dll") not found\n', encoding="utf-8")
autofix._retried.clear()
with mock.patch.object(launcher, "launch") as la, redirect_stdout(io.StringIO()):
    r1 = autofix.try_autofix(exe_b, log_b)
check("botva2-only: перезапуск есть (раньше был тупик)", r1 is True and la.called)
check("пометка inno_silent стоит", autofix.get_fixes(exe_b).get("inno_silent") is True)
check("счётчик autofix_tries не растёт от тихого фолбека",
      autofix._tries_count(exe_b) == 0)
with mock.patch.object(launcher, "launch") as la2, redirect_stdout(io.StringIO()):
    r2 = autofix.try_autofix(exe_b, log_b)
check("та же сессия: второго перезапуска нет", r2 is False and not la2.called)
autofix._retried.clear()   # новая сессия
with mock.patch.object(launcher, "launch") as la3, redirect_stdout(io.StringIO()):
    r3 = autofix.try_autofix(exe_b, log_b)
check("новая сессия: пометка ограничивает повтор", r3 is False and not la3.called)

print("== 4. isbass-лог: тот же тихий фолбек ==")
exe_i = tmp / "setup_isbass.exe"
exe_i.write_bytes(b"MZ")
log_i = tmp / "isbass.log"
log_i.write_text("Runtime Error (at -1:0): Cannot Import dll:<utf8>C:\\Temp\\isbass.dll.\n",
                 encoding="utf-8")
autofix._retried.clear()
with mock.patch.object(launcher, "launch") as la4, redirect_stdout(io.StringIO()):
    r4 = autofix.try_autofix(exe_i, log_i)
check("isbass-only: перезапуск есть", r4 is True and la4.called)
check("isbass: inno_silent", autofix.get_fixes(exe_i).get("inno_silent") is True)

print("== 5. hints-only без скина: перезапуска по-прежнему НЕТ ==")
exe_s = tmp / "game_steam.exe"
exe_s.write_bytes(b"MZ")
log_s = tmp / "steam.log"
log_s.write_text("err:module:import_dll Library steam_api64.dll not found\n", encoding="utf-8")
autofix._retried.clear()
with mock.patch.object(launcher, "launch") as la5, redirect_stdout(io.StringIO()):
    r5 = autofix.try_autofix(exe_s, log_s)
check("steam_api-only: без перезапуска", r5 is False and not la5.called)
check("steam_api-only: без пометки inno_silent",
      not autofix.get_fixes(exe_s).get("inno_silent"))
check("steam_api-only: счётчик не растёт", autofix._tries_count(exe_s) == 0)

print("== 6. ранний выход launch() зовёт фолбек пустого лога ==")
src = (ROOT / "modules" / "launcher.py").read_text(encoding="utf-8")
check("фолбек вызывается и в _finalize_game, и на раннем выходе",
      src.count("maybe_inno_empty_log_fallback(path, log_path)") >= 2)
pos = src.index("launch/early-autofix")
window = src[pos - 600:pos]
check("ранний выход: фолбек ПЕРЕД try_autofix",
      "maybe_inno_empty_log_fallback(path, log_path)" in window
      and window.index("maybe_inno_empty_log_fallback") < window.index("try_autofix"))

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for name in fails:
        print("  FAIL:", name)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ЦЕПОЧКИ РЕПАКОВ ПРОЙДЕНЫ")
