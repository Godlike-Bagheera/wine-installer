#!/usr/bin/env python3
"""Запуск: ранняя смерть показывает код и хвост лога, gamescope — один повтор,
quiet не прячет падения, проблемы DXVK/VKD3D видны до запуска."""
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
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_launch_")

from modules import launcher, state, winetricks  # noqa: E402
from modules import autofix, d3d_detect, gamescope  # noqa: E402
from modules import wine as wine_mod  # noqa: E402
import modules.config as cfg  # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="launch_"))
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


def enter_base(st):
    d = {}
    d["reg"] = st.enter_context(mock.patch.object(launcher.gamestate, "register"))
    d["upd"] = st.enter_context(mock.patch.object(launcher, "update_history"))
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
    st.enter_context(mock.patch.object(autofix, "get_fixes", return_value={"dxvk_off": True}))
    st.enter_context(mock.patch.object(d3d_detect, "detect",
                                       return_value={"ok": True, "imports": []}))
    st.enter_context(mock.patch.object(d3d_detect, "needs_vkd3d", return_value=False))
    st.enter_context(mock.patch.object(state, "USE_GAMESCOPE", False, create=True))
    st.enter_context(mock.patch.object(state, "USE_TTS_NOTIFY", False, create=True))
    return d


print("== 1. quiet не прячет падения ==")
with mock.patch.object(state, "QUIET_MODE", True, create=True):
    check("fixme скрыт", winetricks.filter_line("fixme:toolhelp:blah") is None)
    check("Unhandled exception виден",
          winetricks.filter_line("err:seh:Unhandled exception") is not None)
    check("page fault виден",
          winetricks.filter_line("wine: Unhandled page fault on read") is not None)
with mock.patch.object(state, "QUIET_MODE", False, create=True):
    check("не quiet: всё видно", winetricks.filter_line("fixme:x") == "fixme:x")

print("== 2. ранняя смерть: код + хвост лога ==")
buf = io.StringIO()
with ExitStack() as st:
    d = enter_base(st)
    st.enter_context(mock.patch.object(launcher.subprocess, "Popen",
                                       return_value=FakeProc(rc=1)))
    with redirect_stdout(buf):
        launcher.launch(exe)
out = buf.getvalue()
check("код показан", "завершилась сразу (код 1)" in out)
check("хвост лога показан", "Unhandled exception" in out)
check("не зарегистрирована как живая", not d["reg"].called)
check("история=crash", d["upd"].called and
      d["upd"].call_args.kwargs.get("status") == "crash")

print("== 3. gamescope умер -> один повтор без него ==")
buf = io.StringIO()
with ExitStack() as st:
    d = enter_base(st)
    st.enter_context(mock.patch.object(state, "USE_GAMESCOPE", True, create=True))
    st.enter_context(mock.patch.object(gamescope, "find_gamescope",
                                       return_value="/x/gamescope"))
    st.enter_context(mock.patch.object(gamescope, "supports_flag", return_value=True))
    st.enter_context(mock.patch.object(gamescope, "build_wrapper",
                                       side_effect=lambda base, fsr=False, tearing=False: ["--"] + base))
    pop = st.enter_context(mock.patch.object(launcher.subprocess, "Popen",
                                             side_effect=[FakeProc(rc=1), FakeProc(rc=None)]))
    with redirect_stdout(buf):
        launcher.launch(exe)
out = buf.getvalue()
check("один повтор без gamescope", pop.call_count == 2 and "один повтор БЕЗ gamescope" in out)
second_cmd = pop.call_args_list[1].args[0]
check("второй запуск без обёртки", "gamescope" not in str(second_cmd[0]).lower())
check("после повтора игра зарегистрирована", d["reg"].called)

print("== 4. нет DXVK -> проблема видна до запуска ==")
buf = io.StringIO()
with ExitStack() as st:
    enter_base(st)
    st.enter_context(mock.patch.object(autofix, "get_fixes", return_value={}))
    st.enter_context(mock.patch.object(cfg, "DXVK_DIR", tmp / "nodxvk"))
    dl = st.enter_context(mock.patch.object(wine_mod, "download_dxvk", return_value=False))
    st.enter_context(mock.patch.object(launcher.subprocess, "Popen",
                                       return_value=FakeProc(rc=None)))
    with redirect_stdout(buf):
        launcher.launch(exe)
out = buf.getvalue()
check("DXVK скачивался сам", dl.called)
check("проблема видна до запуска", "Что не получилось подготовить" in out and "wined3d" in out)

print("== 5. allow_gamescope=False не качает gamescope ==")
with ExitStack() as st:
    st.enter_context(mock.patch.object(state, "USE_GAMESCOPE", True, create=True))
    st.enter_context(mock.patch.object(gamescope, "find_gamescope", return_value=None))
    st.enter_context(mock.patch.object(gamescope, "download_gamescope",
                                       side_effect=AssertionError("не должен качать")))
    cmd = launcher._build_cmd(exe, False, allow_gamescope=False)
check("без обёртки и без закачки", "gamescope" not in str(cmd[0]).lower())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ЗАПУСКА ПРОЙДЕНЫ")
