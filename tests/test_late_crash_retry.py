#!/usr/bin/env python3
"""Поздний краш (после ранних 2 с) с заглушенным логом: один автоповтор с
логом Wine (+seh,+loaddll), как на раннем выходе. rc==0 (быстрый успешный
тихий установщик) повторно НЕ запускается. Осмысленный лог — без повтора.

Self-contained: fake HOME, моки launch/autofix. Реальной сети нет."""
import io
import os
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_late_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import launcher, state, autofix  # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="wi_late_roots_"))
NOISE = "  max system bytes = 123456\n  in use bytes = 111111\n"
CRASH = "wine: Unhandled page fault on read access to 0000000000000038\n"


def finalize(exe, log, rc):
    """_finalize_game с моками всего, что трогает систему/сеть."""
    with mock.patch.object(launcher.gamestate, "unregister"), \
         mock.patch.object(launcher, "post_launch"), \
         mock.patch.object(launcher, "update_history"), \
         mock.patch.object(launcher, "show_log"), \
         mock.patch.object(launcher, "_tts_say"), \
         mock.patch.object(autofix, "try_maxfps_rollback", return_value=False), \
         mock.patch.object(state, "AUTOFIX_GAMES", True, create=True), \
         mock.patch.object(launcher, "launch") as la, \
         mock.patch.object(autofix, "try_autofix") as ta, \
         redirect_stdout(io.StringIO()):
        launcher._finalize_game(exe, exe.stem, log, time.time() - 5, rc, set())
    return la, ta


print("== 1. поздний краш rc!=0 + шумовой лог -> один повтор с логом Wine ==")
exe = tmp / "game.exe"
exe.write_bytes(b"MZ" + b"Nullsoft")   # не Inno: фолбек пустого лога не вмешивается
log = tmp / "game.log"
log.write_text(NOISE, encoding="utf-8")
launcher._winedbg_retried.clear()
la, ta = finalize(exe, log, rc=1)
check("повтор запущен", la.called)
check("повтор с WINEDEBUG=+seh,+loaddll",
      la.call_args.kwargs.get("_winedbg") == "+seh,+loaddll")
check("try_autofix на слепом логе не вызван", not ta.called)
la2, ta2 = finalize(exe, log, rc=1)
check("второй раз повтора нет (guard на exe)", not la2.called)
check("дальше обычный автофикс", ta2.called)

print("== 2. rc==0 (быстрый тихий установщик) -> без повтора ==")
exe0 = tmp / "setup_fast.exe"
exe0.write_bytes(b"MZ" + b"Nullsoft")
log0 = tmp / "fast.log"
log0.write_text(NOISE, encoding="utf-8")
launcher._winedbg_retried.clear()
la3, ta3 = finalize(exe0, log0, rc=0)
check("rc=0: повторного запуска нет", not la3.called)
check("rc=0: обычный автофикс", ta3.called)

print("== 3. осмысленный лог -> повтор не нужен, сразу автофикс ==")
exe2 = tmp / "game2.exe"
exe2.write_bytes(b"MZ" + b"Nullsoft")
log2 = tmp / "game2.log"
log2.write_text(NOISE + CRASH, encoding="utf-8")
launcher._winedbg_retried.clear()
la4, ta4 = finalize(exe2, log2, rc=1)
check("осмысленный лог: без повтора", not la4.called)
check("осмысленный лог: автофикс вызван", ta4.called)

print("== 4. Inno с пустым логом: тихий фолбек важнее winedbg-повтора ==")
exe5 = tmp / "setup_inno.exe"
exe5.write_bytes(b"MZ" + b"\x00" * 64 + b"Inno Setup Setup Data (6.2.0)")
log5 = tmp / "inno.log"
log5.write_text("", encoding="utf-8")
launcher._winedbg_retried.clear()
autofix._retried.clear()
la5, ta5 = finalize(exe5, log5, rc=1)
check("фолбек запустил установщик", la5.called)
check("запуск БЕЗ _winedbg (тихая установка, не debug-повтор)",
      "_winedbg" not in (la5.call_args.kwargs or {}))
check("пометка inno_silent стоит", autofix.get_fixes(exe5).get("inno_silent") is True)

print("== 5. AUTOFIX_GAMES выключен -> никаких повторов ==")
exe6 = tmp / "game_off.exe"
exe6.write_bytes(b"MZ" + b"Nullsoft")
log6 = tmp / "off.log"
log6.write_text(NOISE, encoding="utf-8")
launcher._winedbg_retried.clear()
with mock.patch.object(launcher.gamestate, "unregister"), \
     mock.patch.object(launcher, "post_launch"), \
     mock.patch.object(launcher, "update_history"), \
     mock.patch.object(launcher, "show_log"), \
     mock.patch.object(launcher, "_tts_say"), \
     mock.patch.object(autofix, "try_maxfps_rollback", return_value=False), \
     mock.patch.object(state, "AUTOFIX_GAMES", False, create=True), \
     mock.patch.object(launcher, "launch") as la6, \
     mock.patch.object(autofix, "try_autofix") as ta6, \
     redirect_stdout(io.StringIO()):
    launcher._finalize_game(exe6, exe6.stem, log6, time.time() - 5, 1, set())
check("выключено: без повтора и автофикса", not la6.called and not ta6.called)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for name in fails:
        print("  FAIL:", name)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ПОЗДНЕГО КРАШ-РЕТРАЯ ПРОЙДЕНЫ")
