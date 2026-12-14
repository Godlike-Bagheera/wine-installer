#!/usr/bin/env python3
"""Лог падения: осмысленные строки вместо мусора, known-шум скрыт из хвоста
(полный лог цел), «заглушен WINEDEBUG=-all» + один автоповтор с логом Wine."""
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
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_logquiet_")

from modules import launcher, state, autofix, d3d_detect  # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


NOISE = (
    "  max system bytes = 123456\n"
    "  system bytes     = 654321\n"
    "  in use bytes     = 111111\n"
    "libEGL warning: DRI2: failed to create dri2 screen\n"
    "LD_PRELOAD: libgamemodeauto.so: cannot open shared object file: ignored\n"
    "fixme:dbghelp:elf_search_auxv can't find symbol in module\n"
)
CRASH = "wine: Unhandled page fault on read access to 0000000000000038\n"

print("== 1. meaningful_log_lines: шум отфильтрован, суть оставлена ==")
ml = launcher.meaningful_log_lines(NOISE + CRASH)
check("page fault виден", any("page fault" in l for l in ml))
check("шум аллокатора скрыт", not any("system bytes" in l for l in ml))
check("dri2 скрыт", not any("dri2" in l for l in ml))
check("libgamemodeauto скрыт", not any("libgamemodeauto" in l for l in ml))
check("elf_search_auxv скрыт", not any("elf_search_auxv" in l for l in ml))
check("пустой лог -> пусто", launcher.meaningful_log_lines("") == [])

print("== 2. show_log: только шум -> сообщение про WINEDEBUG=-all, полный лог цел ==")
lp = Path(tempfile.mkdtemp(prefix="log_")) / "onlynoise.log"
lp.write_text(NOISE, encoding="utf-8")
buf = io.StringIO()
with redirect_stdout(buf):
    launcher.show_log(lp, lines=30)
out = buf.getvalue()
check("сказано про заглушенный лог", "заглушен WINEDEBUG=-all" in out)
check("шум не показан", "system bytes" not in out and "dri2" not in out)
check("полный лог сохранён на диске", "system bytes" in lp.read_text(encoding="utf-8"))

print("== 3. show_log: осмысленная строка показана, без ложной тревоги ==")
lp2 = lp.parent / "crash.log"
lp2.write_text(NOISE + CRASH, encoding="utf-8")
buf = io.StringIO()
with redirect_stdout(buf):
    launcher.show_log(lp2, lines=30)
out = buf.getvalue()
check("page fault показан", "page fault" in out)
check("ложной тревоги нет", "заглушен WINEDEBUG=-all" not in out)

print("== 4. раннее падение с заглушенным логом -> ОДИН автоповтор с +seh,+loaddll ==")
tmp = Path(tempfile.mkdtemp(prefix="lq_"))
exe = tmp / "g.exe"
exe.write_bytes(b"MZ")
launcher._winedbg_retried.clear()


class FakeProc:
    def __init__(self, rc=1):
        self.stdout = io.StringIO(NOISE)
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


with ExitStack() as st:
    st.enter_context(mock.patch.object(launcher.gamestate, "register"))
    st.enter_context(mock.patch.object(launcher, "update_history"))
    st.enter_context(mock.patch.object(launcher.gamestate, "running", return_value={}))
    st.enter_context(mock.patch.object(launcher, "load_settings", return_value={}))
    st.enter_context(mock.patch.object(launcher, "ensure_prefix", return_value=True))
    st.enter_context(mock.patch.object(launcher, "get_wine_env",
                                       return_value={"WINEPREFIX": str(tmp / "pref")}))
    st.enter_context(mock.patch.object(launcher, "smooth_env",
                                       side_effect=lambda *a, **k: {"WINEDEBUG": "-all"}))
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
    pop = st.enter_context(mock.patch.object(launcher.subprocess, "Popen",
                                             side_effect=[FakeProc(), FakeProc()]))
    buf = io.StringIO()
    with redirect_stdout(buf):
        launcher.launch(exe)
out = buf.getvalue()
check("автоповтор ровно один (2 запуска)", pop.call_count == 2)
check("причина показана", "один повтор с логом Wine" in out)
env2 = pop.call_args_list[1].kwargs.get("env", {})
check("повтор с WINEDEBUG=+seh,+loaddll", env2.get("WINEDEBUG") == "+seh,+loaddll")
check("первый запуск был с -all", pop.call_args_list[0].kwargs.get("env", {}).get("WINEDEBUG") == "-all")

if fails:
    print(f"\nПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("\nВСЕ ПРОВЕРКИ LOG-QUIET ПРОЙДЕНЫ")
