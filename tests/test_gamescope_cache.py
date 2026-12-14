#!/usr/bin/env python3
"""gamescope: per-game кэш отказа, подсказка по stderr, таймаут пробы;
KWin-строка понижена до debug (не мозолит глаза при каждом запуске)."""
import io
import os
import subprocess
import sys
import tempfile
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_gscache_")

from modules import launcher, state, autofix, d3d_detect, gamescope, smooth  # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="gscache_"))
exe = tmp / "game.exe"
exe.write_bytes(b"MZ")


class FakeProc:
    def __init__(self, rc=1, output="err:seh:Unhandled exception at 0x0\n"):
        self.stdout = io.StringIO(output)
        self._rc = rc
        self.pid = 4242

    def wait(self, timeout=None):
        if self._rc is None:
            raise subprocess.TimeoutExpired(cmd="x", timeout=timeout or 0)
        return self._rc

    def poll(self):
        return self._rc


class DummyThread:
    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


def enter_base(st, fixes):
    d = {}
    d["reg"] = st.enter_context(mock.patch.object(launcher.gamestate, "register"))
    st.enter_context(mock.patch.object(launcher, "update_history"))
    st.enter_context(mock.patch.object(launcher.gamestate, "running", return_value={}))
    st.enter_context(mock.patch.object(launcher, "load_settings", return_value={}))
    st.enter_context(mock.patch.object(launcher, "ensure_prefix", return_value=True))
    st.enter_context(mock.patch.object(launcher, "get_wine_env",
                                       return_value={"WINEPREFIX": str(tmp / "pref")}))
    st.enter_context(mock.patch.object(launcher, "smooth_env", return_value={}))
    st.enter_context(mock.patch.object(launcher, "pre_launch"))
    st.enter_context(mock.patch.object(launcher, "post_launch"))
    st.enter_context(mock.patch.object(launcher, "start_compositor_blocker"))
    st.enter_context(mock.patch.object(launcher.threading, "Thread", DummyThread))
    st.enter_context(mock.patch.object(autofix, "get_fixes", return_value=fixes))
    st.enter_context(mock.patch.object(d3d_detect, "detect",
                                       return_value={"ok": True, "imports": []}))
    st.enter_context(mock.patch.object(d3d_detect, "needs_vkd3d", return_value=False))
    st.enter_context(mock.patch.object(state, "USE_TTS_NOTIFY", False, create=True))
    return d


print("== 1. mark_gamescope_off сохраняет per-game флаг и причину ==")
autofix.mark_gamescope_off(exe, "раннее падение (код 1)")
fx = autofix.get_fixes(exe)
check("флаг gamescope_off сохранён", fx.get("gamescope_off") is True)
check("причина сохранена", "раннее падение" in fx.get("gamescope_off_reason", ""))

print("== 2. игра с gamescope_off запускается БЕЗ обёртки ==")
buf = io.StringIO()
with ExitStack() as st:
    enter_base(st, {"dxvk_off": True, "gamescope_off": True})
    st.enter_context(mock.patch.object(state, "USE_GAMESCOPE", True, create=True))
    st.enter_context(mock.patch.object(gamescope, "find_gamescope",
                                       return_value="/x/gamescope"))
    pop = st.enter_context(mock.patch.object(launcher.subprocess, "Popen",
                                             return_value=FakeProc(rc=None)))
    with redirect_stdout(buf):
        launcher.launch(exe)
out = buf.getvalue()
cmd0 = pop.call_args.args[0]
check("обёртка gamescope не применена", "gamescope" not in str(cmd0[0]).lower())
check("строка об отключении показана", "gamescope отключён для этой игры" in out)

print("== 3. раннее падение gamescope -> флаг + подсказка + один повтор ==")
exe2 = tmp / "game2.exe"
exe2.write_bytes(b"MZ")
buf = io.StringIO()
with ExitStack() as st:
    enter_base(st, {"dxvk_off": True})
    st.enter_context(mock.patch.object(state, "USE_GAMESCOPE", True, create=True))
    st.enter_context(mock.patch.object(gamescope, "find_gamescope",
                                       return_value="/x/gamescope"))
    st.enter_context(mock.patch.object(gamescope, "supports_flag", return_value=True))
    st.enter_context(mock.patch.object(gamescope, "build_wrapper",
                                       side_effect=lambda base, fsr=False, tearing=False: ["--"] + base))
    pop = st.enter_context(mock.patch.object(launcher.subprocess, "Popen",
                                             side_effect=[FakeProc(rc=1), FakeProc(rc=None)]))
    with redirect_stdout(buf):
        launcher.launch(exe2)
out = buf.getvalue()
check("один повтор БЕЗ gamescope", pop.call_count == 2 and "один повтор БЕЗ gamescope" in out)
check("подсказка о частых причинах", "Частые причины" in out)
check("флаг записан для этой игры",
      autofix._load_all().get(str(exe2), {}).get("gamescope_off") is True)
check("повтор без обёртки", "gamescope" not in str(pop.call_args_list[1].args[0][0]).lower())

print("== 4. проба --help: таймаут не вешает запуск (консервативно False) ==")
gamescope._flag_cache.clear()
with mock.patch.object(gamescope.subprocess, "run",
                       side_effect=subprocess.TimeoutExpired(cmd="gamescope", timeout=5)):
    check("таймаут -> False", gamescope.supports_flag("/x/gamescope") is False)
gamescope._flag_cache.clear()

print("== 5. KWin-строка — debug, не info при каждом запуске ==")
saved = dict(smooth._comp_state)
smooth._comp_state.clear()
smooth._comp_state.update({"depth": 0, "kind": None})
buf = io.StringIO()
with mock.patch.object(smooth, "detect_compositor", return_value="kde"), \
     mock.patch.object(smooth, "compositor_prepare"), \
     redirect_stdout(buf):
    smooth.pre_launch()
check("KWin-строка не печатается как info", "композитор не гасится" not in buf.getvalue())
smooth._comp_state.clear()
smooth._comp_state.update(saved)

if fails:
    print(f"\nПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("\nВСЕ ПРОВЕРКИ GAMESCOPE-КЭША ПРОЙДЕНЫ")
